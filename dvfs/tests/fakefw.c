/* A stand-in for /system/bin/vcmailbox in the tests (make fake): it answers the tags dvfsmgr-rpi5 uses, like the
 * firmware, from a rate kept in the file "rate" beside it (and a temperature from "temp", when there is one), or fails or hangs as the file "mode" there says (ok, fail,
 * hang; stick: a set is answered with the rate asked for, but the rate stays). It never touches the hardware. A hanging call ends on SIGKILL, so a call that cannot be ended is not modelled.
 *
 *   vcmailbox TAG BUFBYTES REQBYTES VALUES...      prints the property buffer as words, as the real one does */
#include <libgen.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static char dir[512];

static void path(char *out, size_t n, const char *name)
{
    snprintf(out, n, "%s/%s", dir, name);
}

static void answer(unsigned tag, unsigned id, unsigned value)
{
    printf("0x00000020 0x80000000 0x%08x 0x00000008 0x80000008 0x%08x 0x%08x 0x00000000\n", tag, id, value);
}

int main(int argc, char **argv)
{
    char self[512], p[600], mode[16] = "ok";
    snprintf(self, sizeof self, "%s", argv[0]);
    snprintf(dir, sizeof dir, "%s", dirname(self));
    path(p, sizeof p, "mode");
    FILE *f = fopen(p, "r");
    if (f) {
        if (fscanf(f, "%15s", mode) != 1)
            strcpy(mode, "ok");
        fclose(f);
    }
    if (!strcmp(mode, "hang"))
        for (;;)
            pause();
    if (!strcmp(mode, "fail") || argc < 4)
        return 1;
    unsigned tag = (unsigned)strtoul(argv[1], NULL, 0);
    unsigned rate = 1500000000u;
    path(p, sizeof p, "rate");
    if ((f = fopen(p, "r"))) {
        if (fscanf(f, "%u", &rate) != 1)
            rate = 1500000000u;
        fclose(f);
    }
    switch (tag) {
    case 0x00038002: /* set rate: clock id, Hz */
        if (argc < 6)
            return 1;
        rate = (unsigned)strtoul(argv[5], NULL, 0);
        if (strcmp(mode, "stick") && (f = fopen(p, "w"))) {
            fprintf(f, "%u\n", rate);
            fclose(f);
        }
        answer(tag, 3, rate);
        break;
    case 0x00030002: /* rate */
        answer(tag, 3, rate);
        break;
    case 0x00030047: /* measured rate: answers with id 0, as the firmware does */
        answer(tag, 0, rate);
        break;
    case 0x00030003: /* core voltage */
        answer(tag, 1, rate > 1500000000u ? 871000u : 750000u);
        break;
    case 0x00030006: { /* temperature: 45 C, or the m°C in the file "temp" beside it (fakefan.sh writes one) */
        unsigned t = 45000u;
        path(p, sizeof p, "temp");
        if ((f = fopen(p, "r"))) {
            if (fscanf(f, "%u", &t) != 1)
                t = 45000u;
            fclose(f);
        }
        answer(tag, 0, t);
        break;
    }
    case 0x00030046: /* throttled: one value word */
        printf("0x0000001c 0x80000000 0x%08x 0x00000004 0x80000004 0x00000000 0x00000000\n", tag);
        break;
    default:
        return 1;
    }
    return 0;
}
