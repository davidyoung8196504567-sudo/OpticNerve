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
#include <ifaddrs.h>
#include <pwd.h>
#include <net/if.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <screen/screen.h>

#include "panel_draw.h"

#define TITLE_H 110
#define CLOSE_X (W - TITLE_H)
#define HIST 120
#define MAXLV 5
#define BTN_Y (H - 160) /* the level buttons: a row along the bottom, Auto first */
#define BTN_H 96
#define BG 0x10141a /* the host panel's colours */
#define PANEL 0x1b222c
#define GRID 0x2a3340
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
enum { H_MHZ, H_TEMP, H_VOLT, H_FAN, NSERIES }; /* the graph's lines: MHz, m°C, mV, fan per cent; -1 unknown */
static int hist[NSERIES][HIST], nhist;

struct button {
	int x, y, w, h, cmd; /* cmd: -1 Auto, else a level */
	char label[16];
};
static struct button buttons[MAXLV + 1];
static int nbuttons, pressed = -1, close_pressed;
static double end_at; /* when a panel started with SECS closes itself; 0 for never */
static char who[128]; /* user@address for the title bar, as the host's panel shows the target it reached */

/* who: the user this panel runs as and the target's first IPv4 address of an interface that is up and not the
 * loopback (as the launcher finds it); the user alone when there is none. */
static void set_who(void)
{
	struct passwd *pw = getpwuid(getuid());
	struct ifaddrs *all, *i;
	char a[INET_ADDRSTRLEN] = "";
	if (getifaddrs(&all) == 0) {
		for (i = all; i; i = i->ifa_next)
			if (i->ifa_addr && i->ifa_addr->sa_family == AF_INET && (i->ifa_flags & IFF_UP) &&
			    !(i->ifa_flags & IFF_LOOPBACK)) {
				inet_ntop(AF_INET, &((struct sockaddr_in *)(void *)i->ifa_addr)->sin_addr, a, sizeof a);
				break;
			}
		freeifaddrs(all);
	}
	snprintf(who, sizeof who, "%s%s%s", pw ? pw->pw_name : "?", a[0] ? "@" : "", a);
}

static double now_s(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void layout_buttons(void)
{
	nbuttons = nlevels + 1;
	/* one row along the bottom, 40 px in from the sides, 16 px apart */
	int w = (W - 80 - 16 * (nbuttons - 1)) / nbuttons;
	for (int i = 0; i < nbuttons; i++) {
		struct button *b = &buttons[i];
		b->x = 40 + i * (w + 16);
		b->y = BTN_Y;
		b->w = w;
		b->h = BTN_H;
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
		for (int s = 0; s < NSERIES; s++)
			memmove(hist[s], hist[s] + 1, sizeof(int) * (HIST - 1));
		nhist--;
	}
	hist[H_MHZ][nhist] = rate_hz >= 0 ? (int)(rate_hz / 1000000) : -1;
	hist[H_TEMP][nhist] = temp_mc;
	hist[H_VOLT][nhist] = volt_uv >= 0 ? volt_uv / 1000 : -1;
	hist[H_FAN][nhist++] = fan >= 0 ? fan * 100 / 255 : -1;
	return 0;
}

/* A request; it waits for the manager (a hung one is ended by dvfsmgr.sh's watchdog within about 30 s). */
static int send_req(int fd, int cmd, int reql)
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
		e = send_req(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_AUTO);
	} else {
		e = send_req(fd, DVFS_DEVCTL_SET_MODE, DVFS_MODE_SEMI);
		if (!e)
			e = send_req(fd, DVFS_DEVCTL_SET_PWR_LVL, b->cmd);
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

/* The layout of the host's panel (host/dvfs_panel/dvfs_panel.py, David, 2026-12-10), at the screen's size: under the
 * title bar six tiles in two rows of three (the clock, mode, throttle, temperature, voltage and fan), a row of the
 * CPUs' loads, two minutes of clock and temperature, the levels as a row of buttons, and a line for messages. Flat
 * tiles and buttons in the host panel's colours. What does not change from sample to sample is on the layer. */
#define MARGIN 40
#define GAP 16
#define TILE_Y 136
#define TILE_H 184
#define TILE_W ((W - 2 * MARGIN - 2 * GAP) / 3)
static int tile_x(int i) { return MARGIN + (i % 3) * (TILE_W + GAP); }
static int tile_y(int i) { return TILE_Y + (i / 3) * (TILE_H + GAP); }
static const char *TILE_LABEL[6] = { "ARM CLOCK", "MODE", "THROTTLE", "TEMPERATURE", "CORE VOLTAGE", "FAN" };

/* A tile: its name small above (on the layer), the value large and a line about it small below (every frame). */
static void tile_card(int i)
{
	fill(tile_x(i), tile_y(i), TILE_W, TILE_H, PANEL);
	text(tile_x(i) + 28, tile_y(i) + 22, 3, TILE_LABEL[i], DIM);
}
static void tile(int i, const char *value, const char *sub, unsigned col)
{
	text(tile_x(i) + 28, tile_y(i) + 62, 8, value, col);
	text(tile_x(i) + 28, tile_y(i) + TILE_H - 44, 3, sub, DIM);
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

/* The CPUs' loads: one bar each across the screen, its name and load inside it ("CPU0 6%"); amber from 80. */
#define CPU_Y (TILE_Y + 2 * TILE_H + 2 * GAP)
#define CPU_H 56
#define CPU_GAP 20
static int cpu_bar_w(void) { return (W - 2 * MARGIN - CPU_GAP * (ncpu - 1)) / ncpu; }
static int cpu_bar_x(int i) { return MARGIN + i * (cpu_bar_w() + CPU_GAP); }

static void cpu_tracks(void)
{
	for (int i = 0; i < ncpu && i < 8; i++)
		fill(cpu_bar_x(i), CPU_Y, cpu_bar_w(), CPU_H, PANEL);
}

static void cpu_bars(void)
{
	char v[16];
	if (ncpu <= 0 || load[0] < 0) {
		text(MARGIN, CPU_Y + 18, 3, "CPU Load: Not Measured", DIM);
		return;
	}
	for (int i = 0; i < ncpu && i < 8; i++) {
		int x = cpu_bar_x(i), pct = load[i] < 0 ? 0 : load[i] > 100 ? 100 : load[i];
		fill(x, CPU_Y, cpu_bar_w() * pct / 100, CPU_H, pct >= 80 ? AMBER : BLUE);
		snprintf(v, sizeof v, "CPU%d %d%%", i, pct);
		text(x + 14, CPU_Y + 18, 3, v, WHITE);
	}
}

static int map(int v, int lo, int hi, int top, int bottom)
{
	if (v < lo)
		v = lo;
	if (v > hi)
		v = hi;
	return bottom - (v - lo) * (bottom - top) / (hi - lo);
}

/* Two minutes of the clock (blue, on the levels' scale), the temperature (amber, 30 to 80 C), the core voltage
 * (green, 0.70 to 1.00 V) and the fan (violet, 0 to 100 per cent), the newest sample at the right: grid lines at the
 * top, middle and bottom, the top and bottom ones labelled with the four scales' ends. */
#define FANC 0xb48cff
static const char *SERIES_NAME[NSERIES] = { "Clock", "Temperature", "Voltage", "Fan" };
static const unsigned SERIES_COL[NSERIES] = { BLUE, AMBER, GREEN, FANC };
#define GRAPH_Y (CPU_Y + CPU_H + GAP)
#define GRAPH_H (BTN_Y - GAP - GRAPH_Y)
#define GPAD 48
#define PLOT_X0 (MARGIN + GPAD)
#define PLOT_X1 (W - MARGIN - GPAD)
#define PLOT_Y0 (GRAPH_Y + GPAD)
#define PLOT_Y1 (GRAPH_Y + GRAPH_H - GPAD / 2)

/* A scale label: the four series' ends, each in its line's colour, " / " between them in grey. */
static void scale_label(int y, const char *const end[NSERIES])
{
	int x = PLOT_X0 + 6;
	for (int s = 0; s < NSERIES; s++) {
		if (s) {
			text(x, y, 3, " / ", DIM);
			x += text_width(3, " / ");
		}
		text(x, y, 3, end[s], SERIES_COL[s]);
		x += text_width(3, end[s]);
	}
}

static void graph_card(void)
{
	char top[24], bottom[24], deg80[16], deg30[16];
	int lo, hi;
	clock_scale(&lo, &hi);
	fill(MARGIN, GRAPH_Y, W - 2 * MARGIN, GRAPH_H, PANEL);
	for (int k = 0; k < 3; k++)
		fill(PLOT_X0, PLOT_Y0 + k * (PLOT_Y1 - PLOT_Y0) / 2, PLOT_X1 - PLOT_X0, 2, GRID);
	snprintf(top, sizeof top, "%d MHz", hi);
	snprintf(bottom, sizeof bottom, "%d MHz", lo);
	snprintf(deg80, sizeof deg80, "80 %sC", PF_DEG);
	snprintf(deg30, sizeof deg30, "30 %sC", PF_DEG);
	scale_label(PLOT_Y0 - 30, (const char *const[NSERIES]){ top, deg80, "1.00 V", "100%" });
	scale_label(PLOT_Y1 - 30, (const char *const[NSERIES]){ bottom, deg30, "0.70 V", "0%" });
	int x = PLOT_X1; /* the legend, right to left */
	for (int s = NSERIES - 1; s >= 0; s--) {
		text_r(x, GRAPH_Y + 14, 3, SERIES_NAME[s], SERIES_COL[s]);
		x -= text_width(3, SERIES_NAME[s]) + 20;
	}
}

static void graph(void)
{
	int lo, hi, w = PLOT_X1 - PLOT_X0;
	clock_scale(&lo, &hi);
	const int s_lo[NSERIES] = { lo, 30000, 700, 0 }, s_hi[NSERIES] = { hi, 80000, 1000, 100 };
	/* A short run of unknown samples (the manager reports the clock unknown until its next sample after a change,
	 * up to 1 s) is bridged by a straight line, so a change draws as a slope; a longer one stays a gap. */
	enum { BRIDGE = 3 };
	for (int s = 0; s < NSERIES; s++) {
		int prev = -1, prev_x = 0, unknown = 0;
		for (int i = 0; i < nhist; i++) {
			int v = hist[s][i];
			if (v < 0) {
				if (++unknown > BRIDGE)
					prev = -1;
				continue;
			}
			unknown = 0;
			int px = PLOT_X0 + (HIST - nhist + i) * w / (HIST - 1);
			int py = map(v, s_lo[s], s_hi[s], PLOT_Y0, PLOT_Y1);
			if (prev >= 0)
				line_aa(prev_x, prev, px, py, 3, SERIES_COL[s], 1);
			else
				disc(px, py, 2, SERIES_COL[s], 1);
			prev = py;
			prev_x = px;
		}
	}
}

/* What the layer was drawn for: the status present or not, the levels and the CPUs; another makes a new layer. */
static int layer_key = -1;

static void draw(void)
{
	char v[48], sub[64];
	int lo, hi;
	clock_scale(&lo, &hi);
	int key = have_status ? 1 + nlevels * 2 + ncpu * 16 + (lo + hi) * 256 : 0;
	if (key != layer_key || !layer_restore()) { /* the parts that do not change from sample to sample, drawn once */
		fill(0, 0, W, H, BG); /* tests/regression/test_target.py front_panel() tells this panel by it */
		title_bar(TITLE_H, 0);
		text(60, 27, 8, "Raspberry Pi 5 Power", 0xffffff);
		text_r(CLOSE_X - 40, 38, 3, "DVFS Manager dvfsmgr-rpi5", 0x7fe0a0);
		if (have_status) {
			for (int i = 0; i < 6; i++)
				tile_card(i);
			cpu_tracks();
			graph_card();
		}
		layer_save();
		layer_key = key;
	}
	if (close_pressed)
		close_button(TITLE_H, 1);
	if (end_at > 0) { /* a panel that closes itself says when, so that its end is not taken for a crash */
		char t[160];
		int left = (int)(end_at - now_s() + 0.999);
		snprintf(t, sizeof t, "%s - Closes In %d:%02d", who, left / 60, left % 60);
		text_r(CLOSE_X - 40, 72, 3, t, left <= 60 ? AMBER : 0x7fe0a0);
	} else
		text_r(CLOSE_X - 40, 72, 3, who, 0x7fe0a0);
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
	snprintf(v, sizeof v, "%ld MHz", rate_hz / 1000000);
	snprintf(sub, sizeof sub, "Measured %ld MHz", measured_hz / 1000000);
	/* the clock, voltage, temperature and fan in their graph lines' colours; the temperature red from cap_on (the
	 * manager's lower threshold), since amber is its colour below it */
	tile(0, rate_hz > 0 ? v : "-", sub, BLUE);
	snprintf(v, sizeof v, "%d.%03d V", volt_uv / 1000000, volt_uv / 1000 % 1000);
	tile(4, v, "Read Only", GREEN);
	snprintf(v, sizeof v, "%d.%d %sC", temp_mc / 1000, temp_mc / 100 % 10, PF_DEG);
	snprintf(sub, sizeof sub, "Levels Off At %d %sC", cap_off / 1000, PF_DEG);
	tile(3, v, sub, temp_mc >= cap_on ? RED : AMBER);
	snprintf(v, sizeof v, "%d%%", fan * 100 / 255);
	snprintf(sub, sizeof sub, "%d Of 255", fan);
	tile(5, fan >= 0 ? v : "-", fan >= 0 ? sub : "", FANC);
	snprintf(sub, sizeof sub, "Level %d%s", level, semi ? (controller_pid == getpid() ? " (This Panel)" : " (Other Client)") : "");
	tile(1, semi ? "Fixed" : "Auto", sub, WHITE);
	snprintf(v, sizeof v, "0x%x", throttled);
	snprintf(sub, sizeof sub, "Firmware %s", fw_state);
	tile(2, throttled ? v : "OK", sub, throttled ? RED : GREEN);
	cpu_bars();
	graph();

	/* the levels: Auto and a button a level, the one held (or Auto) lit, a pressed one darker, one the manager does
	 * not allow (lowest only) dimmed */
	for (int i = 0; i < nbuttons; i++) {
		const struct button *b = &buttons[i];
		int on = (b->cmd < 0 && !semi) || (semi && b->cmd == level);
		int off = b->cmd >= 0 && b->cmd < allowed_from;
		fill(b->x, b->y, b->w, b->h, i == pressed ? 0x2b6cb0 : on ? BLUE : PANEL);
		text_c(b->x + b->w / 2, b->y + (b->h - 28) / 2, 4, b->label, on ? BG : off ? DIM : WHITE);
	}

	const char *line = message[0] ? message : "";
	char reason[128];
	if (strcmp(lowest_only, "none") && lowest_only[0]) {
		snprintf(reason, sizeof reason, "Lowest Level Only: %s", lowest_only);
		for (char *p = reason; *p; p++)
			if (*p == '_')
				*p = ' ';
		line = reason;
	}
	text(MARGIN, BTN_Y + BTN_H + 14, 3, line, AMBER);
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
	set_who();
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
