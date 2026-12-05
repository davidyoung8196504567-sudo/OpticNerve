/* dvfsmgr-rpi5: sets the Raspberry Pi 5's ARM clock among a table of levels, and serves QNX's DVFS requests
 * (<hw/dvfs_api.h>) on /dev/dvfs, with a key-value status on /dev/dvfs_ext.
 *
 *   dvfsmgr-rpi5 [-l 2400,1500] [-t off_c,on_c] [-p prio] [-v]
 *   dvfsmgr-rpi5 -r [-f] the restore: ends this manager's firmware calls still running (abandoned or orphaned), sets
 *                        1500 MHz and reads it back twice, 1 s apart; exit status 0 only when both read 1500 MHz,
 *                        the record of calls could be read and no recorded call is left. It refuses while a manager runs, unless -f (dvfsmgr.sh's guardian,
 *                        after it has killed the manager)
 *
 * Runs as root (it reads the CPU idle times of process 1 and attaches under /dev). The firmware is reached through
 * /system/bin/vcmailbox, one child per transaction with a 1 s limit. It runs FIFO at -p (default 64, the first
 * privileged priority), above every unprivileged thread; the firmware calls can still wait while threads at priority
 * 63 keep every CPU busy (README: accepted). At its end, by SIGTERM, SIGINT, SIGHUP or SIGQUIT,
 * it sets 1500 MHz; so does dvfsmgr.sh after any end. With the firmware stalled (three failed calls in a row) and the
 * rate not known to be 1500 MHz, or with 1500 MHz wanted and not reached after three of its sets in a row, it ends
 * itself (exit 3), so that dvfsmgr.sh's restore runs. Each tick ends by writing its
 * sample number to BEAT_SHM; dvfsmgr.sh's guardian kills a manager whose number stops moving, and restores. The fan
 * is not read here: /dev/fan has no time limit (power_panel reads it). */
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
#include <sys/mman.h>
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

#ifndef VCMAILBOX /* make fake sets another, for the tests */
#define VCMAILBOX "/system/bin/vcmailbox"
#endif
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
#define MGR_PID_FILE "/dev/shmem/dvfsmgr-rpi5.pid" /* written by dvfsmgr.sh */
#define BEAT_SHM "/dvfsmgr-rpi5.beat" /* /dev/shmem/dvfsmgr-rpi5.beat */
static char *beat;                    /* mapped once: writing it is a store, not a kernel call that could block */
#define MAX_KIDS 16 /* the calls one manager may have; one slot more is kept for the 1500 MHz set and its reading */
#define NKIDS (MAX_KIDS + 1)
static pid_t kids[NKIDS];
static int safe_call; /* set while the 1500 MHz set and its reading are made: they may take the kept slot */

/* The record: one line of 10 digits for each slot (0 when free), always written whole with one write() at its
 * start, which /dev/shmem serves as one message, and read with one read(): it is never seen half written, without a
 * rename. A process that writes it takes the file there when it is root's regular file of the record's size that
 * only root can read or write, and writes it in place; it makes it anew (O_EXCL after the unlink: /dev/shmem has no
 * symbolic links, and its sticky bit keeps other users from removing or replacing root's
 * files) only when no file is there or the one there is not such a file, so that a record that cannot be opened or
 * written is kept. Before each write the open file is checked to be the one at the name still. A file there that
 * this process has not read (kill_calls keeps the one it read open) is written over only when it names no live call
 * but this process's own. It is removed when no call is left. */
#define REC_LINE 11
static int rec_fd = -1;
static int rec_dirty;  /* the last write failed: written again each tick until it is not */
static int rec_unread; /* the record there could not be read (kill_calls): it is neither written nor removed */

static int rec_foreign(int fd);

/* The record there, open for writing in place, when it is root's regular file of the record's size with no group or
 * other permission; -1 when no file is there or the one there is not such a file (to be made anew); -2 when it could
 * not be told (an open or fstat failing otherwise: errno), or when it is root's regular file of another size or mode
 * that names another process's live call (EBUSY, as kill_calls honours it), so that it is kept. (st_nlink is not
 * looked at.) */
static int rec_open_existing(void)
{
    int fd = open(KIDS_FILE, O_RDWR | O_CLOEXEC);
    struct stat st;
    if (fd < 0) {
        int e = errno;
        if (e == ENOENT || (lstat(KIDS_FILE, &st) == 0 && !(st.st_uid == 0 && S_ISREG(st.st_mode))))
            return -1; /* nothing there, or not root's file: replaced */
        errno = e;
        return -2;
    }
    if (fstat(fd, &st) != 0) {
        int e = errno;
        close(fd);
        errno = e;
        return -2;
    }
    if (st.st_uid == 0 && S_ISREG(st.st_mode) && !(st.st_mode & 077) && st.st_size == REC_LINE * NKIDS)
        return fd;
    int foreign = st.st_uid == 0 && S_ISREG(st.st_mode) && rec_foreign(fd);
    close(fd);
    if (foreign) {
        fprintf(stderr, "dvfsmgr: the record %s names another process's calls, or could not be read: not written "
                        "over\n", KIDS_FILE);
        errno = EBUSY;
        return -2;
    }
    return -1;
}

static int is_call(pid_t pid);

/* 1 when the record open at fd names a live call that is not one of this process's (or cannot be read) */
static int rec_foreign(int fd)
{
    char b[REC_LINE * NKIDS + 1];
    ssize_t len = pread(fd, b, sizeof b - 1, 0);
    if (len < 0)
        return 1;
    b[len] = 0;
    for (char *s = b, *end; *s; s = end) {
        long pid = strtol(s, &end, 10);
        if (end == s) {
            end = s + 1;
            continue;
        }
        int ours = 0;
        for (int i = 0; i < NKIDS; i++)
            ours |= kids[i] == (pid_t)pid;
        if (pid > 0 && !ours && is_call((pid_t)pid))
            return 1;
    }
    return 0;
}

static int kids_save(void)
{
    char b[REC_LINE * NKIDS + 1];
    for (int i = 0; i < NKIDS; i++)
        snprintf(b + i * REC_LINE, REC_LINE + 1, "%010d\n", kids[i]);
    if (rec_unread) { /* the calls it may name are not known: it stays as it is */
        errno = EIO;
        rec_dirty = 1;
        return -1;
    }
    for (int t = 0; t < 4; t++) {
        if (rec_fd >= 0) { /* still the file at the name? (it may have been removed, or another made there) */
            struct stat o, p;
            int gone = stat(KIDS_FILE, &p) != 0;
            if (gone && errno != ENOENT)
                break;
            if (gone || fstat(rec_fd, &o) != 0 || o.st_ino != p.st_ino || o.st_dev != p.st_dev) {
                close(rec_fd);
                rec_fd = -1;
            }
        }
        if (rec_fd < 0) {
            rec_fd = rec_open_existing();
            if (rec_fd == -2) { /* not known to be replaceable: kept */
                rec_fd = -1;
                break;
            }
            if (rec_fd >= 0 && rec_foreign(rec_fd)) { /* another process's record, not read here: kept */
                close(rec_fd);
                rec_fd = -1;
                fprintf(stderr, "dvfsmgr: the record %s names another process's calls, or could not be read: not "
                                "written over\n", KIDS_FILE);
                errno = EBUSY;
                break;
            }
        }
        if (rec_fd < 0) { /* someone else's file made between the unlink and the open: again */
            unlink(KIDS_FILE);
            rec_fd = open(KIDS_FILE, O_RDWR | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
            if (rec_fd < 0) {
                if (errno == ENOMEM || errno == ENOSPC)
                    break;
                continue;
            }
        }
        ssize_t n = pwrite(rec_fd, b, REC_LINE * NKIDS, 0);
        if (n == REC_LINE * NKIDS) {
            rec_dirty = 0;
            return 0;
        }
        if (n >= 0) /* short: errno says nothing about it */
            errno = EIO;
        else if (errno == ENOMEM || errno == ENOSPC) /* a new file would fare no better: the old one is kept */
            break;
        if (t == 1) { /* twice on this descriptor, then the file opened again (made anew only as above) */
            close(rec_fd);
            rec_fd = -1;
        }
    }
    fprintf(stderr, "dvfsmgr: the record %s not written: %s\n", KIDS_FILE, strerror(errno));
    rec_dirty = 1;
    return -1;
}

/* 0 when it was there and is now set (or cleared); -1 when the table is full. */
static int kids_set(pid_t old, pid_t now)
{
    for (int i = 0; i < NKIDS; i++)
        if (kids[i] == old) {
            kids[i] = now;
            kids_save();
            return 0;
        }
    return -1;
}

/* 1 while the process runs the program named (a process ID can be reused); only a process that is not there
 * (ENOENT, ESRCH) or runs another program counts as gone: any other error counts as still there. */
static int runs(pid_t pid, const char *name)
{
    char path[64], exe[256] = {0};
    snprintf(path, sizeof path, "/proc/%d/exefile", pid);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return errno != ENOENT && errno != ESRCH;
    ssize_t n = read(fd, exe, sizeof exe - 1);
    close(fd);
    return n <= 0 || strstr(exe, name) != NULL;
}

static int is_call(pid_t pid)
{
    return runs(pid, "vcmailbox");
}

/* The calls abandoned earlier that have ended since: reaped and dropped from the record (G-10). */
static void reap_abandoned(void)
{
    int changed = 0, st;
    for (int i = 0; i < NKIDS; i++)
        if (kids[i] && (waitpid(kids[i], &st, WNOHANG) == kids[i] || !is_call(kids[i]))) {
            kids[i] = 0;
            changed = 1;
        }
    if (changed)
        kids_save();
}

/* Kills every recorded call (each process ID once), then waits up to 1 s in all for them to go; keeps only the
 * survivors in the record and returns how many there are. */
static int add_pid(pid_t *all, int n, pid_t pid)
{
    for (int k = 0; k < n; k++)
        if (all[k] == pid)
            return n;
    if (pid > 0 && n < 2 * NKIDS)
        all[n++] = pid;
    return n;
}

static int kill_calls(void)
{
    pid_t all[2 * NKIDS];
    int n = 0;
    char b[REC_LINE * NKIDS + 1];
    struct stat fst;
    int fd = open(KIDS_FILE, O_RDWR | O_CLOEXEC);
    /* root's record there that cannot be read may name a call still running: then nothing is written over it or
     * removed, and the result is not 0, so that no restore is confirmed. Anything else there is removed below. */
    rec_unread = 0;
    if (fd < 0 && errno != ENOENT) {
        struct stat l;
        if (lstat(KIDS_FILE, &l) == 0)
            rec_unread = l.st_uid == 0 && S_ISREG(l.st_mode);
        else
            rec_unread = errno != ENOENT;
    }
    if (fd >= 0 && fstat(fd, &fst) != 0)
        rec_unread = 1;
    else if (fd >= 0 && fst.st_uid == 0 && S_ISREG(fst.st_mode)) { /* only root's record */
        ssize_t len = read(fd, b, sizeof b - 1);
        if (len < 0)
            rec_unread = 1;
        b[len > 0 ? len : 0] = 0;
        for (char *s = b, *end; *s; s = end) {
            long pid = strtol(s, &end, 10);
            if (end == s) {
                end = s + 1;
                continue;
            }
            n = add_pid(all, n, (pid_t)pid);
        }
    }
    if (fd >= 0 && !rec_unread && !(fst.st_mode & 077) && fst.st_size == REC_LINE * NKIDS && fst.st_uid == 0 &&
        S_ISREG(fst.st_mode)) { /* the record read here is the one written, in place: no other is taken unread */
        if (rec_fd >= 0)
            close(rec_fd);
        rec_fd = fd;
    } else if (fd >= 0)
        close(fd);
    for (int i = 0; i < NKIDS; i++)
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
        if (all[i] && left < MAX_KIDS) /* the kept slot stays free */
            kids[left++] = all[i];
    if (rec_unread) {
        fprintf(stderr, "dvfsmgr: the record %s could not be read: kept\n", KIDS_FILE);
        return left + 1;
    }
    if (left) {
        kids_save();
    } else {
        if (rec_fd >= 0)
            close(rec_fd);
        rec_fd = -1;
        unlink(KIDS_FILE);
        unlink("/dev/shmem/dvfsmgr-rpi5.calls.new"); /* left by the version before (it could not be renamed) */
    }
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

    int slot = 0, slots = safe_call ? NKIDS : MAX_KIDS;
    while (slot < slots && kids[slot])
        slot++;
    if (slot == slots) { /* a call that could not be recorded could not be ended: none is made */
        fprintf(stderr, "dvfsmgr: %d firmware calls did not end; no more calls\n", MAX_KIDS);
        return -1;
    }
    int p[2];
    if (pipe(p) < 0)
        return -1;
    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, p[1], 1);
    posix_spawn_file_actions_adddup2(&fa, p[1], 2);
    posix_spawn_file_actions_addclose(&fa, p[0]);
    /* The child is held until it is in the record, so that no call runs unrecorded; its signals are at their
     * defaults and none is blocked (the manager ignores some). It runs at the manager's priority: a call takes about
     * 10 ms and no measurable CPU time (measured), and a lower one would let the load starve it here as well. */
    posix_spawnattr_t at;
    posix_spawnattr_init(&at);
    sigset_t all, none;
    sigfillset(&all);
    sigemptyset(&none);
    posix_spawnattr_setsigdefault(&at, &all);
    posix_spawnattr_setsigmask(&at, &none);
    /* one call for all three: setxflags replaces the flags saved before it */
    posix_spawnattr_setxflags(&at, POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_HOLD);
    pid_t pid;
    int rc = posix_spawn(&pid, VCMAILBOX, &fa, &at, argv, NULL);
    posix_spawn_file_actions_destroy(&fa);
    posix_spawnattr_destroy(&at);
    close(p[1]);
    if (rc != 0) {
        close(p[0]);
        return -1;
    }
    kids[slot] = pid;
    if (kids_save() != 0 && !safe_call) { /* not recorded, it could not be ended by a restore: it does not run
                                            * (the 1500 MHz set and its reading run all the same) */
        kill(pid, SIGKILL);
        close(p[0]);
        for (int i = 0; i < 200; i++) {
            if (waitpid(pid, NULL, WNOHANG) == pid) {
                kids[slot] = 0;
                break;
            }
            usleep(10000);
        }
        return -1;
    }
    kill(pid, SIGCONT);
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

static long last_set_hz = -1; /* the rate of the last set, by the tick or for a client */

static int fw_set_rate(long hz)
{
    last_set_hz = hz;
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

/* ---- the tick: sample, decide, apply ---- */

static long tick_max_ms, beat_gap_max_ms; /* the longest tick and the longest gap between beats, in /dev/dvfs_ext */
static struct timespec beat_at;

static long ms_between(const struct timespec *a, const struct timespec *b)
{
    return (long)(b->tv_sec - a->tv_sec) * 1000 + (b->tv_nsec - a->tv_nsec) / 1000000;
}

/* A rate set for a client (a request, or a closed hold): at most one each 100 ms, so that clients cannot drive the
 * firmware calls without limit; one that comes sooner is left to the next tick. */
static int client_set(long want)
{
    static struct timespec last;
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (last.tv_sec && ms_between(&last, &now) < 100)
        return -1;
    last = now;
    return fw_set_rate(want);
}

static void tick(void)
{
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    reap_abandoned();
    if (rec_dirty)
        kids_save();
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
    in.fan = -1;
    load_sample(&in);

    if (S.fw == DC_FW_STALLED && in.rate_hz != (long)DC_SAFE_MHZ * 1000000L) {
        fprintf(stderr, "dvfsmgr: firmware not answering, rate not known to be %d MHz: ending for the restore\n",
                DC_SAFE_MHZ);
        safe_call = 1;
        fw_set_rate((long)DC_SAFE_MHZ * 1000000L); /* one last try; the guardian's restore follows */
        exit(3);
    }
    int level = dc_tick(&S, &in);
    long want = (long)S.mhz[level] * 1000000L;
    /* 1500 MHz wanted and not reached after three of its sets in a row (each failing, or not taking), while the reads
     * in between answer and so keep the firmware from counting as stalled: the end, for the guardian's restore (V-03;
     * the count: dc_safe_miss) */
    static int safe_misses;
    if (dc_safe_miss(&safe_misses, want, in.rate_hz, last_set_hz)) {
        fprintf(stderr, "dvfsmgr: %d MHz set three times and not reached: ending for the restore\n", DC_SAFE_MHZ);
        safe_call = 1;
        fw_set_rate(want);
        exit(3);
    }
    if (in.rate_hz < 0 || labs(in.rate_hz - want) > 1000000L)
        fw_set_rate(want);
    if (verbose)
        fprintf(stderr, "dvfsmgr: sample %d %ld Hz %d mC throttled 0x%x level %d\n", in.seq, in.rate_hz, in.temp_mc,
                (unsigned)in.throttled, level);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    long dur = ms_between(&t0, &t1);
    if (dur > tick_max_ms)
        tick_max_ms = dur;
    if (beat_at.tv_sec) {
        long gap = ms_between(&beat_at, &t1);
        if (gap > beat_gap_max_ms)
            beat_gap_max_ms = gap;
    }
    beat_at = t1;
    if (beat) {
        char b[12];
        snprintf(b, sizeof b, "%010d\n", in.seq);
        memcpy(beat, b, 11);
    }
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
        if ((S.last.rate_hz < 0 || labs(S.last.rate_hz - want) > 1000000L) && client_set(want) == 0)
            S.last.rate_hz = -1;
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
        if (!o->id && o->len >= 0 && o->len < 4000)
            o->len += snprintf(o->text + o->len, 4096 - (size_t)o->len, "tick_max_ms %ld\nbeat_gap_max_ms %ld\n",
                               tick_max_ms, beat_gap_max_ms);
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
        if (client_set(want) == 0)
            S.last.rate_hz = -1; /* unknown until the next sample reads it */
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o);
}

/* 1 while a manager other than this process runs: the one dvfsmgr.sh recorded, or one serving /dev/dvfs. */
static int manager_runs(void)
{
    int pid = 0;
    FILE *f = fopen(MGR_PID_FILE, "r");
    struct stat fst;
    if (f && fstat(fileno(f), &fst) == 0 && fst.st_uid == 0 && fscanf(f, "%d", &pid) == 1 && pid != getpid() &&
        pid > 0 && runs(pid, "dvfsmgr-rpi5")) {
        fclose(f);
        return 1;
    }
    if (f)
        fclose(f);
    return access("/dev/dvfs", F_OK) == 0;
}

/* -r: the restore, for dvfsmgr.sh. */
static int restore(int force)
{
    if (!force && manager_runs()) {
        fprintf(stderr, "dvfsmgr: a manager runs: no restore (dvfsmgr.sh stop ends it and restores)\n");
        return 4;
    }
    safe_call = 1;
    int stuck = kill_calls();
    if (stuck && rec_unread) /* its calls are not known: as below */
        fprintf(stderr, "dvfsmgr: the record %s could not be read: restore not confirmable\n", KIDS_FILE);
    else if (stuck) /* a set still in the driver could land after ours: set anyway, but not confirmed, so that the
                     * guardian sets again until it is confirmed (every 5 s, 120 times, then every 60 s) */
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
    int saved = errno; /* the interrupted call's EINTR is checked after this returns */
    stopping = 1;
    /* a signal that lands after the loop's check but before the receive blocks would wait for the next tick */
    if (stop_coid != -1)
        MsgSendPulse(stop_coid, -1, STOP_CODE, 0);
    errno = saved;
}

int main(int argc, char **argv)
{
    int mhz[DC_MAX_LEVELS] = {2400, 1500}, n = 2, off_c = 70, on_c = 65, prio = 64, c;
    signal(SIGCHLD, SIG_DFL); /* an ignored SIGCHLD would reap the calls before their waitpid, in -r too */
    if (argc >= 2 && !strcmp(argv[1], "-r"))
        return restore(argc == 3 && !strcmp(argv[2], "-f"));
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
            fprintf(stderr, "usage: dvfsmgr-rpi5 [-l 2400,1500] [-t 70,65] [-p 64] [-v] | -r [-f]\n");
            return 2;
        }
    }
    struct sched_param sp = {.sched_priority = prio};
    int e = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (e != 0) { /* the priority keeps unprivileged load from starving the manager: no manager without it */
        fprintf(stderr, "dvfsmgr: could not run at priority %d FIFO: %s\n", prio, strerror(e));
        return 2;
    }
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
    dc_init(&S, mhz, n);
    S.off_mc = off_c * 1000;
    S.on_mc = on_c * 1000;
    if (load_init() != 0)
        fprintf(stderr, "dvfsmgr: idle threads not found; no load input, Auto holds the lowest level\n");

    if (access("/dev/dvfs", F_OK) == 0) {
        fprintf(stderr, "dvfsmgr: /dev/dvfs exists: another manager is running\n");
        return 1;
    }
    if (kill_calls()) {
        if (rec_unread) /* its calls could not be ended, nor ours recorded */
            return 1;
        fprintf(stderr, "dvfsmgr: firmware calls of an earlier manager did not end; kept in %s\n", KIDS_FILE);
    }
    /* the heartbeat, created anew (O_EXCL after the unlink: nothing planted is used) */
    shm_unlink(BEAT_SHM);
    int bfd = shm_open(BEAT_SHM, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (bfd < 0 || ftruncate(bfd, 11) == -1 ||
        (beat = mmap(NULL, 11, PROT_READ | PROT_WRITE, MAP_SHARED, bfd, 0)) == MAP_FAILED) {
        perror("dvfsmgr: heartbeat");
        return 1;
    }
    close(bfd);
    memcpy(beat, "0000000000\n", 11);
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
    safe_call = 1;
    int stuck = kill_calls();
    for (int i = 0; i < 3; i++) {
        unsigned v;
        if (fw_set_rate((long)DC_SAFE_MHZ * 1000000L) == 0 && fw_get(TAG_GET_RATE, CLK_ARM, &v) == 0 &&
            v == (unsigned)DC_SAFE_MHZ * 1000000u) {
            if (stuck || kill_calls()) { /* a stuck set could still land: the guardian's restore keeps watch */
                fprintf(stderr, "dvfsmgr: ended, rate %d MHz, but %s\n", DC_SAFE_MHZ,
                        rec_unread ? "the record of calls could not be read" : "firmware calls did not end");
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
