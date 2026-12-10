/* dvfs_hold: a client of dvfsmgr-rpi5 through QNX's DVFS requests on /dev/dvfs.
 *
 *   dvfs_hold -read [ext]   print /dev/dvfs (or /dev/dvfs_ext) and exit
 *   dvfs_hold -status       print the binary status (DVFS_DEVCTL_GETSTATUS) and exit
 *   dvfs_hold -level N      fix level N (semi-automatic mode) until stdin closes or a signal
 *   dvfs_hold -min N        hold minimum level N in automatic mode until stdin closes or a signal
 *   dvfs_hold -serve        line commands on stdin, answers on stdout (the host panel's channel):
 *                             status | auto | level N | max | lowest | min N | unmin | mode N
 *                           status answers the /dev/dvfs_ext text and a line "."; the others "ok" or "err NAME".
 *                           The manager does not read the fan (its /dev/fan has no time limit), so -serve does, in a
 *                           thread of its own as the Pi's power panel does: status's "fan" line carries the fan's
 *                           level (0 to 255) when it was read in the last 3 s, -1 otherwise (David, 2026-12-10: the
 *                           fan on the host panels too).
 * Whatever it holds ends when it exits, since the manager ties a hold to the open file. */
#include <devctl.h>
#include <sys/types.h>

#include <hw/dvfs_api.h>

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int send(int fd, int cmd, int reql)
{
    dvfs_data_t d = {reql, 0, getpid()};
    return devctl(fd, cmd, &d, sizeof d, NULL);
}

static int print_file(const char *path, FILE *out)
{
    int fd = open(path, O_RDONLY);
    if (fd < 0)
        return errno;
    char b[4096];
    ssize_t n;
    while ((n = read(fd, b, sizeof b)) > 0)
        fwrite(b, 1, (size_t)n, out);
    close(fd);
    return 0;
}

/* The fan, for -serve: a thread reads /dev/fan once a second, so that a fan driver that stops answering stops only
 * the fan's value (it goes to -1 after 3 s), not the status and the commands. */
static pthread_mutex_t fan_lock = PTHREAD_MUTEX_INITIALIZER;
static int fan_level = -1;
static time_t fan_at; /* CLOCK_MONOTONIC seconds of the last read; 0 for none */

static time_t now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec;
}

static void *fan_reader(void *arg)
{
    (void)arg;
    for (;;) {
        int f = -1, fd = open("/dev/fan", O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            char b[16] = {0};
            if (read(fd, b, sizeof b - 1) > 0)
                f = atoi(b);
            close(fd);
        }
        pthread_mutex_lock(&fan_lock);
        fan_level = f;
        fan_at = f >= 0 ? now_s() : 0;
        pthread_mutex_unlock(&fan_lock);
        sleep(1);
    }
    return NULL;
}

/* status: /dev/dvfs_ext with its "fan" line (the manager's -1) holding the fan read here, then "." */
static void print_status(void)
{
    char b[4096];
    ssize_t n = -1;
    int fd = open("/dev/dvfs_ext", O_RDONLY);
    if (fd >= 0) {
        n = read(fd, b, sizeof b - 1);
        close(fd);
    }
    pthread_mutex_lock(&fan_lock);
    int f = fan_at && now_s() - fan_at <= 3 ? fan_level : -1;
    pthread_mutex_unlock(&fan_lock);
    if (n > 0) {
        b[n] = 0;
        for (char *line = b, *end; *line; line = end) {
            end = strchr(line, '\n');
            end = end ? end + 1 : line + strlen(line);
            if (!strncmp(line, "fan ", 4))
                printf("fan %d\n", f);
            else
                fwrite(line, 1, (size_t)(end - line), stdout);
        }
    }
    printf(".\n");
    fflush(stdout);
}

static void answer(int e)
{
    if (e == EOK)
        printf("ok\n");
    else
        printf("err %s\n", strerror(e));
    fflush(stdout);
}

static void wait_end(void)
{
    char b[64];
    while (read(0, b, sizeof b) > 0)
        ;
}

static void on_signal(int sig)
{
    (void)sig;
    _exit(0); /* the open file closes with the process, and the hold with it */
}

int main(int argc, char **argv)
{
    if (argc >= 2 && !strcmp(argv[1], "-read")) {
        int e = print_file(argc >= 3 && !strcmp(argv[2], "ext") ? "/dev/dvfs_ext" : "/dev/dvfs", stdout);
        if (e)
            fprintf(stderr, "dvfs_hold: %s\n", strerror(e));
        return e ? 1 : 0;
    }
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    signal(SIGHUP, on_signal);
    signal(SIGPIPE, on_signal);
    int fd = open("/dev/dvfs", argc >= 2 && !strcmp(argv[1], "-status") ? O_RDONLY : O_RDWR);
    if (fd < 0) {
        fprintf(stderr, "dvfs_hold: /dev/dvfs: %s\n", strerror(errno));
        return 1;
    }
    if (argc >= 2 && !strcmp(argv[1], "-status")) {
        dvfs_status_t st;
        int e = devctl(fd, DVFS_DEVCTL_GETSTATUS, &st, sizeof st, NULL);
        if (e) {
            fprintf(stderr, "dvfs_hold: GETSTATUS: %s\n", strerror(e));
            return 1;
        }
        printf("mode %d\npwrlevl %d\ntotal_pwrlvl %d\nfreq %d\nvolt %d\ntemperature %d\ncpuload", st.mode, st.pwrlevl,
               st.total_pwrlvl, st.freq, st.volt, st.temperature);
        for (int i = 0; i < 32 && st.cpuload[i] >= -1; i++) {
            if (st.cpuload[i] == -1 && i >= 4)
                break;
            printf(" %d", st.cpuload[i]);
        }
        printf("\n");
        return 0;
    }
    if (argc >= 3 && (!strcmp(argv[1], "-level") || !strcmp(argv[1], "-min"))) {
        int n = atoi(argv[2]), e;
        if (!strcmp(argv[1], "-level")) {
            e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
            if (!e)
                e = send(fd, DVFS_DEVCTL_SET_PWR_LVL, n);
        } else {
            e = send(fd, DVFS_DEVCTL_SET_MIN, n);
        }
        if (e) {
            fprintf(stderr, "dvfs_hold: %s\n", strerror(e));
            return 1;
        }
        fprintf(stderr, "dvfs_hold: holding %s %d until stdin closes\n", argv[1] + 1, n);
        wait_end();
        return 0;
    }
    if (argc >= 2 && !strcmp(argv[1], "-serve")) {
        char line[128];
        pthread_t ft;
        if (pthread_create(&ft, NULL, fan_reader, NULL) == 0)
            pthread_detach(ft);
        while (fgets(line, sizeof line, stdin)) {
            int n = 0;
            if (!strncmp(line, "status", 6)) {
                print_status();
            } else if (!strncmp(line, "auto", 4)) {
                answer(send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_AUTO));
            } else if (sscanf(line, "level %d", &n) == 1) {
                int e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
                answer(e ? e : send(fd, DVFS_DEVCTL_SET_PWR_LVL, n));
            } else if (!strncmp(line, "max", 3)) {
                int e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
                answer(e ? e : send(fd, DVFS_DEVCTL_RUN_MAX, 0));
            } else if (!strncmp(line, "lowest", 6)) {
                int e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
                answer(e ? e : send(fd, DVFS_DEVCTL_RUN_MIN, 0));
            } else if (sscanf(line, "min %d", &n) == 1) {
                answer(send(fd, DVFS_DEVCTL_SET_MIN, n));
            } else if (sscanf(line, "mode %d", &n) == 1) {
                answer(send(fd, DVFS_DEVCTL_SET_MODE, n));
            } else if (!strncmp(line, "unmin", 5)) {
                answer(send(fd, DVFS_DEVCTL_UNSET_MIN, 0));
            } else {
                answer(EINVAL);
            }
        }
        return 0;
    }
    fprintf(stderr, "usage: dvfs_hold -read [ext] | -status | -level N | -min N | -serve\n");
    return 2;
}
