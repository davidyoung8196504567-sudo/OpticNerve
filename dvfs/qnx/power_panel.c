/*
 * power_panel: a full-screen QNX Screen application that shows and sets the Raspberry Pi 5's ARM clock through
 * dvfsmgr-rpi5. It shows the clock (as set and as measured), the core voltage, the temperature, the fan, the mode,
 * the throttle word, the load of each CPU and two minutes of clock and temperature; buttons set Auto or a level.
 *
 *   power_panel [SECS]      runs until closed (the X in the title bar) or killed, or for SECS seconds, with a
 *                           countdown in the title bar
 *
 * The values come from the manager's /dev/dvfs_ext and the fan's /dev/fan, read once a second by a thread of their
 * own (neither has a time limit), and the requests (QNX's DVFS devctls) go through /dev/dvfs, held open. A level set here is held by that open file, so it ends when the
 * panel ends and the manager returns to Auto. Without the manager the panel says so and tries again each second.
 * The text uses the font of agent/demo/panel_draw.h (its degree sign is PF_DEG). The graph and the
 * CPU bars are laid out as the host's panel (host/dvfs_panel/dvfs_panel.py) draws them.
 */
#define _QNX_SOURCE
#include <devctl.h>
#include <sys/types.h>

#include <hw/dvfs_api.h>

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <screen/screen.h>

#include "panel_draw.h"

#define TITLE_H 110
#define CLOSE_X (W - TITLE_H)
#define HIST 120
#define MAXLV 5
#define SEG_X 60 /* the level buttons: one pill of segments along the bottom */
#define SEG_Y 840
#define SEG_W (W - 120)
#define SEG_H 96
#define CARD 0x1b222c
#define DIM 0x8a96a6
#define BLUE 0x3fa9f5
#define AMBER 0xf5a623
#define RED 0xe5484d
#define GREEN 0x3ecf8e
#define WHITE 0xe8edf3

static int dvfs_fd = -1;
static int have_status;
static int nlevels, mhz[MAXLV], level, allowed_from, semi, controller_pid, sample;
static long rate_hz, measured_hz;
static int volt_uv, temp_mc, fan, ncpu, load[8], cap_off = 70000, cap_on = 65000;
static unsigned throttled;
static char lowest_only[96], fw_state[16], message[96];
static int hist_mhz[HIST], hist_temp[HIST], nhist;

struct button {
	int x, y, w, h, cmd; /* cmd: -1 Auto, else a level */
	char label[16];
};
static struct button buttons[MAXLV + 1];
static int nbuttons, pressed = -1, close_pressed;
static double end_at; /* when a panel started with SECS closes itself; 0 for never */

static double now_s(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void layout_buttons(void)
{
	nbuttons = nlevels + 1;
	/* the segments of one pill along the bottom (SEG_X, SEG_Y, SEG_W x SEG_H), 6 px inside its edge */
	int w = (SEG_W - 12) / nbuttons;
	for (int i = 0; i < nbuttons; i++) {
		struct button *b = &buttons[i];
		b->x = SEG_X + 6 + i * w;
		b->y = SEG_Y + 6;
		b->w = w;
		b->h = SEG_H - 12;
		b->cmd = i == 0 ? -1 : i - 1;
		if (i == 0)
			snprintf(b->label, sizeof b->label, "Auto");
		else
			snprintf(b->label, sizeof b->label, "%d MHz", mhz[i - 1]);
	}
}

/* The reader thread does every open and read that has no time limit (/dev/dvfs_ext, /dev/dvfs and /dev/fan: a
 * manager or a fan driver that stops answering), so that the drawing thread, the close box and the SECS end go on. */
static pthread_mutex_t rlock = PTHREAD_MUTEX_INITIALIZER;
static char rbuf[4096];
static int rlen, rfan = -1;
static double rat = -100; /* when the reader last read the status */

static void *reader(void *arg)
{
	(void)arg;
	for (;;) {
		char b[sizeof rbuf];
		ssize_t n = -1;
		int fd = open("/dev/dvfs_ext", O_RDONLY | O_CLOEXEC);
		if (fd >= 0) {
			n = read(fd, b, sizeof b - 1);
			close(fd);
		}
		int f = -1;
		fd = open("/dev/fan", O_RDONLY | O_CLOEXEC);
		if (fd >= 0) {
			char fb[16] = { 0 };
			if (read(fd, fb, sizeof fb - 1) > 0)
				f = atoi(fb);
			close(fd);
		}
		pthread_mutex_lock(&rlock);
		int need = dvfs_fd < 0;
		pthread_mutex_unlock(&rlock);
		int dfd = n > 0 && need ? open("/dev/dvfs", O_RDWR | O_CLOEXEC) : -1;
		pthread_mutex_lock(&rlock);
		if (n > 0) {
			memcpy(rbuf, b, (size_t)n);
			rlen = (int)n;
			rat = now_s();
			if (dfd >= 0)
				dvfs_fd = dfd;
		} else if (dvfs_fd >= 0) { /* the manager went away: open it again when it is back */
			close(dvfs_fd);
			dvfs_fd = -1;
		}
		rfan = f;
		pthread_mutex_unlock(&rlock);
		sleep(1);
	}
	return NULL;
}

/* Takes the reader's last status; 0 when it is under 3 s old. */
static int read_status(void)
{
	char buf[sizeof rbuf];
	pthread_mutex_lock(&rlock);
	int n = rlen;
	memcpy(buf, rbuf, (size_t)n);
	fan = rfan;
	double at = rat;
	pthread_mutex_unlock(&rlock);
	if (n <= 0 || now_s() - at > 3)
		return -1;
	buf[n] = 0;
	int old_n = nlevels, old_mhz0 = mhz[0];
	for (char *line = strtok(buf, "\n"); line; line = strtok(NULL, "\n")) {
		char *v = strchr(line, ' ');
		if (!v)
			continue;
		*v++ = 0;
		if (!strcmp(line, "sample"))
			sample = atoi(v);
		else if (!strcmp(line, "mode"))
			semi = !strcmp(v, "semi");
		else if (!strcmp(line, "controller_pid"))
			controller_pid = atoi(v);
		else if (!strcmp(line, "level"))
			level = atoi(v);
		else if (!strcmp(line, "allowed_from"))
			allowed_from = atoi(v);
		else if (!strcmp(line, "levels")) {
			nlevels = 0;
			for (char *p = v; *p && nlevels < MAXLV;) {
				mhz[nlevels++] = (int)strtol(p, &p, 10);
				if (*p == ',')
					p++;
				else
					break;
			}
		} else if (!strcmp(line, "lowest_only"))
			snprintf(lowest_only, sizeof lowest_only, "%s", v);
		else if (!strcmp(line, "firmware"))
			snprintf(fw_state, sizeof fw_state, "%s", v);
		else if (!strcmp(line, "cap_off_mc"))
			cap_off = atoi(v);
		else if (!strcmp(line, "cap_on_mc"))
			cap_on = atoi(v);
		else if (!strcmp(line, "temp_mc"))
			temp_mc = atoi(v);
		else if (!strcmp(line, "throttled"))
			throttled = (unsigned)strtoul(v, NULL, 0);
		else if (!strcmp(line, "rate_hz"))
			rate_hz = atol(v);
		else if (!strcmp(line, "measured_hz"))
			measured_hz = atol(v);
		else if (!strcmp(line, "volt_uv"))
			volt_uv = atoi(v);
		else if (!strcmp(line, "load")) {
			ncpu = 0;
			for (char *p = v; *p && ncpu < 8;) {
				load[ncpu++] = (int)strtol(p, &p, 10);
				if (*p == ',')
					p++;
				else
					break;
			}
		}
	}
	if (nlevels != old_n || mhz[0] != old_mhz0)
		layout_buttons();
	if (nhist == HIST) {
		memmove(hist_mhz, hist_mhz + 1, sizeof(int) * (HIST - 1));
		memmove(hist_temp, hist_temp + 1, sizeof(int) * (HIST - 1));
		nhist--;
	}
	hist_mhz[nhist] = rate_hz >= 0 ? (int)(rate_hz / 1000000) : -1;
	hist_temp[nhist++] = temp_mc;
	return 0;
}

/* A request; it waits for the manager (a hung one is ended by dvfsmgr.sh's watchdog within about 30 s). */
static int send(int fd, int cmd, int reql)
{
	dvfs_data_t d = { reql, 0, getpid() };
	return devctl(fd, cmd, &d, sizeof d, NULL);
}

static void press(const struct button *b)
{
	int e;
	/* its own copy, taken under the lock: the reader may close dvfs_fd meanwhile, and the number be reused */
	pthread_mutex_lock(&rlock);
	int fd = have_status && dvfs_fd >= 0 ? fcntl(dvfs_fd, F_DUPFD_CLOEXEC, 0) : -1;
	pthread_mutex_unlock(&rlock);
	if (fd < 0) {
		snprintf(message, sizeof message, "No DVFS Manager");
		return;
	}
	if (b->cmd < 0) {
		e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_AUTO);
	} else {
		e = send(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
		if (!e)
			e = send(fd, DVFS_DEVCTL_SET_PWR_LVL, b->cmd);
	}
	if (e == EBUSY)
		snprintf(message, sizeof message, "Refused: Another Client Holds The Level");
	else if (e)
		snprintf(message, sizeof message, "Refused: %s", strerror(e));
	else
		snprintf(message, sizeof message, "Set: %s", b->label);
	close(fd);
	read_status();
}

/* A reading on a card: its name small above (on the layer), the value large (scale 8: a 353 px card takes
 * "0.750 V") and a line about it small below (every frame). */
static void reading_card(int x, int y, int w, int h, const char *label)
{
	card(x, y, w, h, CARD_R, CARD);
	text(x + 24, y + 22, 4, label, DIM);
}
static void reading(int x, int y, int h, const char *value, const char *sub, unsigned col)
{
	text(x + 24, y + 60, 8, value, col);
	text(x + 24, y + h - 32, 3, sub, DIM);
}

/* The clock's scale: the manager's lowest and highest levels (2400 to 1500 MHz before its levels are read). */
static void clock_scale(int *lo, int *hi)
{
	*lo = 1500, *hi = 2400;
	if (nlevels > 0) {
		*lo = *hi = mhz[0];
		for (int i = 1; i < nlevels; i++) {
			*lo = mhz[i] < *lo ? mhz[i] : *lo;
			*hi = mhz[i] > *hi ? mhz[i] : *hi;
		}
		if (*lo == *hi) /* one level: a scale around it */
			*lo -= 100, *hi += 100;
	}
}

/* The clock on a card: an arc from the lowest level to the highest, filled to the rate set (the measured one while
 * the manager's rate is unknown, just after a level change), the rate in big digits in the middle. The card, the
 * arc's track, its ticks and its end labels are on the layer; the fill and the numbers are drawn every frame. */
#define GAUGE_X 60
#define GAUGE_Y 160
#define GAUGE_W 640
#define GAUGE_H 640
#define GAUGE_CX (GAUGE_X + GAUGE_W / 2)
#define GAUGE_CY (GAUGE_Y + GAUGE_H / 2 + 10)
#define GAUGE_R 230
static const float GAUGE_A0 = 0.75f * (float)M_PI, GAUGE_A1 = 2.25f * (float)M_PI;

static void gauge_card(void)
{
	char v[16];
	int lo, hi;
	clock_scale(&lo, &hi);
	card(GAUGE_X, GAUGE_Y, GAUGE_W, GAUGE_H, CARD_R, CARD);
	text(GAUGE_X + 40, GAUGE_Y + 30, 4, "ARM CLOCK", DIM);
	arc_aa(GAUGE_CX, GAUGE_CY, GAUGE_R, 34, GAUGE_A0, GAUGE_A1, 0x2a3340, 0x2a3340, 1);
	for (int i = 0; i <= 9; i++) { /* ticks inside the arc */
		float a = GAUGE_A0 + i * (GAUGE_A1 - GAUGE_A0) / 9;
		line_aa(GAUGE_CX + (GAUGE_R - 32) * cosf(a), GAUGE_CY + (GAUGE_R - 32) * sinf(a),
			GAUGE_CX + (GAUGE_R - 44) * cosf(a), GAUGE_CY + (GAUGE_R - 44) * sinf(a), 3, DIM, 1);
	}
	snprintf(v, sizeof v, "%d", lo);
	text_c(GAUGE_CX + (int)(GAUGE_R * cosf(GAUGE_A0)), GAUGE_CY + (int)(GAUGE_R * sinf(GAUGE_A0)) + 24, 3, v, DIM);
	snprintf(v, sizeof v, "%d", hi);
	text_c(GAUGE_CX + (int)(GAUGE_R * cosf(GAUGE_A1)), GAUGE_CY + (int)(GAUGE_R * sinf(GAUGE_A1)) + 24, 3, v, DIM);
	text_c(GAUGE_CX, GAUGE_CY + 40, 5, "MHz", DIM);
}

static void gauge(void)
{
	char v[32];
	int lo, hi;
	clock_scale(&lo, &hi);
	long shown = rate_hz > 0 ? rate_hz : measured_hz;
	float frac = clamp01((shown / 1000000.0f - lo) / (float)(hi - lo));
	if (frac > 0.01f) {
		float a1 = GAUGE_A0 + frac * (GAUGE_A1 - GAUGE_A0);
		arc_aa(GAUGE_CX, GAUGE_CY, GAUGE_R, 34 + 36, GAUGE_A0, a1, BLUE, BLUE, 0.06f); /* a glow in two bands */
		arc_aa(GAUGE_CX, GAUGE_CY, GAUGE_R, 34 + 16, GAUGE_A0, a1, BLUE, BLUE, 0.1f);
		arc_aa(GAUGE_CX, GAUGE_CY, GAUGE_R, 34, GAUGE_A0, a1, 0x2f9bff, 0x4df2e6, 1);
	}
	if (rate_hz > 0)
		snprintf(v, sizeof v, "%ld", rate_hz / 1000000);
	else
		snprintf(v, sizeof v, "-"); /* unknown until the manager's next sample */
	text_c(GAUGE_CX, GAUGE_CY - 62, 12, v, 0xffffff);
	snprintf(v, sizeof v, "Measured %ld MHz", measured_hz / 1000000);
	text_c(GAUGE_CX, GAUGE_CY + 95, 4, v, 0x7fe0a0);
}

static int map(int v, int lo, int hi, int top, int bottom)
{
	if (v < lo)
		v = lo;
	if (v > hi)
		v = hi;
	return bottom - (v - lo) * (bottom - top) / (hi - lo);
}

/* Two minutes of the clock (blue, on the levels' scale) and the temperature (orange, 30 to 80 C) as lines on a
 * card right of the gauge, the newest sample at the right, as the host's panel (host/dvfs_panel) draws them: grid
 * lines at the top, middle and bottom, the top and bottom ones labelled with both scales. The card, the grid and the
 * labels are on the layer; the lines are drawn every frame. */
#define GRAPH_X 740
#define GRAPH_Y 540
#define GRAPH_W (W - 60 - GRAPH_X)
#define GRAPH_H 260
#define PLOT_X0 (GRAPH_X + 30)
#define PLOT_X1 (GRAPH_X + GRAPH_W - 30)
#define PLOT_Y0 (GRAPH_Y + 70)
#define PLOT_Y1 (GRAPH_Y + GRAPH_H - 24)

static void graph_card(void)
{
	char v[48];
	int lo, hi;
	clock_scale(&lo, &hi);
	card(GRAPH_X, GRAPH_Y, GRAPH_W, GRAPH_H, CARD_R, CARD);
	text(GRAPH_X + 40, GRAPH_Y + 22, 4, "LAST TWO MINUTES", DIM);
	int tw = text_width(3, "Temperature");
	text_r(PLOT_X1, GRAPH_Y + 26, 3, "Temperature", AMBER);
	text_r(PLOT_X1 - tw - 24, GRAPH_Y + 26, 3, "Clock", BLUE);
	for (int k = 0; k < 3; k++)
		fill(PLOT_X0, PLOT_Y0 + k * (PLOT_Y1 - PLOT_Y0) / 2, PLOT_X1 - PLOT_X0, 2, 0x2a3340);
	snprintf(v, sizeof v, "%d MHz / 80 %sC", hi, PF_DEG);
	text(PLOT_X0 + 6, PLOT_Y0 + 10, 3, v, DIM);
	snprintf(v, sizeof v, "%d MHz / 30 %sC", lo, PF_DEG);
	text(PLOT_X0 + 6, PLOT_Y1 - 30, 3, v, DIM);
}

static void graph(void)
{
	int lo, hi, x0 = PLOT_X0, w = PLOT_X1 - PLOT_X0;
	clock_scale(&lo, &hi);
	for (int s = 0; s < 2; s++) {
		int prev = -1, prev_x = 0;
		for (int i = 0; i < nhist; i++) {
			int v = s ? hist_temp[i] : hist_mhz[i];
			if (v < 0) {
				prev = -1;
				continue;
			}
			int px = x0 + (HIST - nhist + i) * w / (HIST - 1);
			int py = s ? map(v, 30000, 80000, PLOT_Y0, PLOT_Y1) : map(v, lo, hi, PLOT_Y0, PLOT_Y1);
			if (prev >= 0)
				line_aa(prev_x, prev, px, py, 3.5f, s ? AMBER : BLUE, 1);
			else
				disc(px, py, 2, s ? AMBER : BLUE, 1);
			prev = py;
			prev_x = px;
		}
	}
}

/* The CPUs' loads: one row of bars on a card along the bottom, below the levels, each bar with its name and load
 * inside it ("CPU0 6%") as the host's panel draws them. The card and the tracks are on the layer; the bars and the
 * text are drawn every frame. */
#define CPU_X 60
#define CPU_Y 960
#define CPU_W (W - 120)
#define CPU_H 100
#define CPU_GAP 20
#define BAR_H 52
static int cpu_bar_w(void) { return (CPU_W - 40 - CPU_GAP * (ncpu - 1)) / ncpu; }
static int cpu_bar_x(int i) { return CPU_X + 20 + i * (cpu_bar_w() + CPU_GAP); }
#define BAR_Y (CPU_Y + (CPU_H - BAR_H) / 2)

static void cpu_card(void)
{
	card(CPU_X, CPU_Y, CPU_W, CPU_H, CARD_R, CARD);
	for (int i = 0; i < ncpu && i < 8; i++)
		rrect(cpu_bar_x(i), BAR_Y, cpu_bar_w(), BAR_H, 10, 0x2a3340, 0x2a3340, 1);
}

static void cpu_bars(void)
{
	char v[16];
	if (ncpu <= 0 || load[0] < 0) {
		text(CPU_X + 40, BAR_Y + 12, 4, "CPU Load: Not Measured", DIM);
		return;
	}
	for (int i = 0; i < ncpu && i < 8; i++) {
		int x = cpu_bar_x(i), w = cpu_bar_w(), pct = load[i] < 0 ? 0 : load[i] > 100 ? 100 : load[i];
		if (pct > 0) {
			int fw = w * pct / 100;
			unsigned col = pct >= 80 ? AMBER : BLUE;
			rrect(x, BAR_Y, fw < 20 ? 20 : fw, BAR_H, 10, col, col, 1);
		}
		snprintf(v, sizeof v, "CPU%d %d%%", i, pct);
		text(x + 16, BAR_Y + 12, 4, v, WHITE);
	}
}

/* The readings' cards: three in each of two rows, right of the gauge; the graph's card below them. */
#define CARD_W 353
#define CARD_H 170
#define CARDS_X 740
#define CARD_GAP 30
static const char *CARD_LABEL[6] = { "CORE VOLTAGE", "TEMPERATURE", "FAN", "MODE", "THROTTLE", "SAMPLE" };
static int card_x(int i) { return CARDS_X + (i % 3) * (CARD_W + CARD_GAP); }
static int card_y(int i) { return i < 3 ? 160 : 350; }

/* What the layer was drawn for: the status present or not, the levels and the CPUs; another makes a new layer. */
static int layer_key = -1;

static void draw(void)
{
	char v[48], sub[64];
	int lo, hi;
	clock_scale(&lo, &hi);
	int key = have_status ? 1 + nlevels * 2 + ncpu * 16 + (lo + hi) * 256 : 0;
	if (key != layer_key || !layer_restore()) { /* the parts that do not change from sample to sample, drawn once */
		fill(0, 0, W, H, 0x10141a); /* tests/regression/test_target.py front_panel() tells this panel by it */
		title_bar(TITLE_H, 0);
		text(60, 27, 8, "Raspberry Pi 5 Power", 0xffffff);
		text_r(CLOSE_X - 40, 38, 3, "DVFS Manager dvfsmgr-rpi5", 0x7fe0a0);
		if (have_status) {
			gauge_card();
			for (int i = 0; i < 6; i++)
				reading_card(card_x(i), card_y(i), CARD_W, CARD_H, CARD_LABEL[i]);
			graph_card();
			shadow(SEG_X, SEG_Y, SEG_W, SEG_H, SEG_H / 2, 12, 6, 0x000000, 0.45f);
			rrect(SEG_X, SEG_Y, SEG_W, SEG_H, SEG_H / 2, 0x2b3545, 0x232c39, 1);
			rrect_border(SEG_X, SEG_Y, SEG_W, SEG_H, SEG_H / 2, 2, EDGE, 1);
			cpu_card();
		}
		layer_save();
		layer_key = key;
	}
	if (close_pressed)
		close_button(TITLE_H, 1);
	if (end_at > 0) { /* a panel that closes itself says when, so that its end is not taken for a crash */
		int left = (int)(end_at - now_s() + 0.999);
		snprintf(v, sizeof v, "Closes In %d:%02d", left / 60, left % 60);
		text_r(CLOSE_X - 40, 72, 3, v, left <= 60 ? AMBER : 0x7fe0a0);
	} else
		text_r(CLOSE_X - 40, 72, 3, "Raspberry Pi 5 - QNX 8", 0x7fe0a0);
	if (!have_status) {
		/* this boot's start of the manager still to come (opticnerve_deploy.py boot on -dvfs: about 2 min after boot,
		 * its flag says pending until then): not a missing manager */
		char f[16] = { 0 };
		int fd = open("/dev/shmem/opticnerve-dvfs-boot", O_RDONLY | O_CLOEXEC);
		if (fd >= 0) {
			if (read(fd, f, sizeof f - 1) < 0)
				f[0] = 0;
			close(fd);
		}
		if (!strncmp(f, "pending", 7)) {
			text(60, 200, 10, "DVFS Manager Starting", 0xf5a623);
			text(60, 320, 5, "It Starts About 2 Min After Boot", 0x8a96a6);
		} else {
			text(60, 200, 10, "No DVFS Manager", 0xe5484d);
			text(60, 320, 5, "Start it with: dvfsmgr.sh start", 0x8a96a6);
		}
		return;
	}
	gauge();
	snprintf(v, sizeof v, "%d.%03d V", volt_uv / 1000000, volt_uv / 1000 % 1000);
	reading(card_x(0), card_y(0), CARD_H, v, "Read Only", WHITE);
	snprintf(v, sizeof v, "%d.%d %sC", temp_mc / 1000, temp_mc / 100 % 10, PF_DEG);
	snprintf(sub, sizeof sub, "Levels Off At %d %sC", cap_off / 1000, PF_DEG);
	reading(card_x(1), card_y(1), CARD_H, v, sub, temp_mc >= cap_off ? RED : temp_mc >= cap_on ? AMBER : WHITE);
	snprintf(v, sizeof v, "%d", fan);
	reading(card_x(2), card_y(2), CARD_H, v, "Of 255", WHITE);
	snprintf(sub, sizeof sub, "Level %d%s", level, semi ? (controller_pid == getpid() ? " (This Panel)" : " (Other Client)") : "");
	reading(card_x(3), card_y(3), CARD_H, semi ? "Fixed" : "Auto", semi ? sub : "Set By The Manager", BLUE);
	snprintf(v, sizeof v, "0x%x", throttled);
	snprintf(sub, sizeof sub, "Firmware %s", fw_state);
	reading(card_x(4), card_y(4), CARD_H, throttled ? v : "OK", sub, throttled ? RED : GREEN);
	snprintf(v, sizeof v, "%d", sample);
	reading(card_x(5), card_y(5), CARD_H, v, "Once A Second", WHITE);
	cpu_bars();

	const char *line = message[0] ? message : "";
	char reason[128];
	if (strcmp(lowest_only, "none") && lowest_only[0]) {
		snprintf(reason, sizeof reason, "Lowest Level Only: %s", lowest_only);
		for (char *p = reason; *p; p++)
			if (*p == '_')
				*p = ' ';
		line = reason;
	}
	text(60, 808, 3, line, AMBER);

	/* the levels: one pill of segments (on the layer), the level held (or Auto) lit, a pressed one darker, one the
	 * manager does not allow (lowest only) dimmed */
	for (int i = 0; i < nbuttons; i++) {
		const struct button *b = &buttons[i];
		int on = (b->cmd < 0 && !semi) || (semi && b->cmd == level);
		int off = b->cmd >= 0 && b->cmd < allowed_from;
		if (i == pressed)
			rrect(b->x, b->y, b->w, b->h, b->h / 2, 0x2b6cb0, 0x2b6cb0, 1);
		else if (on)
			rrect(b->x, b->y, b->w, b->h, b->h / 2, 0x4fb0ff, 0x1f7fd8, 1);
		text_c(b->x + b->w / 2, b->y + (b->h - 35) / 2, 5, b->label, on || i == pressed ? 0xffffff : off ? 0x5a6676 : 0xd0d8e2);
	}
	graph();
}

int main(int argc, char **argv)
{
	int secs = argc > 1 ? atoi(argv[1]) : 0;
	screen_context_t ctx;
	screen_window_t win;
	if (screen_create_context(&ctx, SCREEN_APPLICATION_CONTEXT) != 0 || screen_create_window(&win, ctx) != 0) {
		perror("screen");
		return 1;
	}
	screen_display_t *displays;
	int count = 0, size[2] = { 1920, 1080 };
	screen_get_context_property_iv(ctx, SCREEN_PROPERTY_DISPLAY_COUNT, &count);
	displays = calloc((size_t)(count > 0 ? count : 1), sizeof(*displays));
	screen_get_context_property_pv(ctx, SCREEN_PROPERTY_DISPLAYS, (void **)displays);
	screen_get_display_property_iv(displays[0], SCREEN_PROPERTY_SIZE, size);
	free(displays);
	W = size[0];
	H = size[1];
	int usage = SCREEN_USAGE_WRITE | SCREEN_USAGE_NATIVE, format = SCREEN_FORMAT_RGBA8888, pos[2] = { 0, 0 };
	screen_set_window_property_iv(win, SCREEN_PROPERTY_USAGE, &usage);
	screen_set_window_property_iv(win, SCREEN_PROPERTY_FORMAT, &format);
	screen_set_window_property_iv(win, SCREEN_PROPERTY_SIZE, size);
	screen_set_window_property_iv(win, SCREEN_PROPERTY_BUFFER_SIZE, size);
	screen_set_window_property_iv(win, SCREEN_PROPERTY_POSITION, pos);
	screen_set_window_property_cv(win, SCREEN_PROPERTY_ID_STRING, 18, "opticnerve-power");
	if (screen_create_window_buffers(win, 2) != 0) {
		perror("buffers");
		return 1;
	}
	screen_buffer_t bufs[2];
	screen_get_window_property_pv(win, SCREEN_PROPERTY_RENDER_BUFFERS, (void **)bufs);
	int back = 0, dirty[4] = { 0, 0, W, H };

	screen_event_t ev;
	screen_create_event(&ev);
	pthread_t rt;
	if (pthread_create(&rt, NULL, reader, NULL) != 0) {
		perror("power_panel: reader thread");
		return 1;
	}
	pthread_detach(rt);
	double t0 = now_s(), next = 0;
	end_at = secs ? t0 + secs : 0;
	int closed = 0, last_buttons = 0, changed = 1;
	while (!closed && (!secs || now_s() - t0 < secs)) {
		if (now_s() >= next) {
			next = now_s() + 1.0;
			have_status = read_status() == 0;
			changed = 1;
		}
		if (changed) {
			screen_get_buffer_property_pv(bufs[back], SCREEN_PROPERTY_POINTER, (void **)&fb);
			screen_get_buffer_property_iv(bufs[back], SCREEN_PROPERTY_STRIDE, &stride);
			draw();
			screen_post_window(win, bufs[back], 1, dirty, 0);
			back ^= 1;
			changed = 0;
		}
		double left = next - now_s();
		if (screen_get_event(ctx, ev, left > 0 ? (uint64_t)(left * 1e9) : 0) != 0) {
			perror("power_panel: screen_get_event");
			break;
		}
		int type = SCREEN_EVENT_NONE;
		screen_get_event_property_iv(ev, SCREEN_PROPERTY_TYPE, &type);
		if (type == SCREEN_EVENT_CLOSE) {
			fprintf(stderr, "power_panel: closed by the window manager\n");
			break;
		}
		if (type != SCREEN_EVENT_POINTER)
			continue;
		int p[2] = { 0, 0 }, b = 0;
		screen_get_event_property_iv(ev, SCREEN_PROPERTY_SOURCE_POSITION, p);
		screen_get_event_property_iv(ev, SCREEN_PROPERTY_BUTTONS, &b);
		int down = b & SCREEN_LEFT_MOUSE_BUTTON, was = last_buttons & SCREEN_LEFT_MOUSE_BUTTON;
		last_buttons = b;
		if (down && !was) { /* a press: on a button or the close box */
			for (int i = 0; i < nbuttons; i++)
				if (p[0] >= buttons[i].x && p[0] < buttons[i].x + buttons[i].w && p[1] >= buttons[i].y &&
				    p[1] < buttons[i].y + buttons[i].h)
					pressed = i;
			close_pressed = p[0] >= CLOSE_X && p[1] < TITLE_H;
			changed = pressed >= 0 || close_pressed;
		} else if (!down && was) { /* a release acts if it is on what was pressed */
			if (close_pressed && p[0] >= CLOSE_X && p[1] < TITLE_H) {
				fprintf(stderr, "power_panel: closed from the panel\n");
				closed = 1;
			}
			if (pressed >= 0) {
				const struct button *bt = &buttons[pressed];
				if (p[0] >= bt->x && p[0] < bt->x + bt->w && p[1] >= bt->y && p[1] < bt->y + bt->h)
					press(bt);
			}
			pressed = -1;
			close_pressed = 0;
			changed = 1;
		}
	}
	fprintf(stderr, "power_panel: ended after %.1f s\n", now_s() - t0);
	if (dvfs_fd >= 0)
		close(dvfs_fd); /* the panel's level, if any, ends here */
	screen_destroy_window(win);
	screen_destroy_context(ctx);
	return 0;
}
