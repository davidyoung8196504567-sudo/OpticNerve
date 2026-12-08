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
 * The text uses the font of agent/demo/panel_draw.h, which has no %, / or degree sign.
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
	int gap = 30, w = (W - 120 - gap * (nbuttons - 1)) / nbuttons;
	for (int i = 0; i < nbuttons; i++) {
		struct button *b = &buttons[i];
		b->x = 60 + i * (w + gap);
		b->y = H - 170;
		b->w = w;
		b->h = 120;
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

static void tile(int x, int y, int w, int h, const char *label, const char *value, const char *sub, unsigned col)
{
	fill(x, y, w, h, 0x1b222c);
	text(x + 30, y + 20, 5, label, 0x8a96a6);
	text(x + 30, y + 68, 10, value, col); /* scale 10: the largest size with letters */
	text(x + 30, y + h - 40, 4, sub, 0x8a96a6);
}

static int map(int v, int lo, int hi, int top, int bottom)
{
	if (v < lo)
		v = lo;
	if (v > hi)
		v = hi;
	return bottom - (v - lo) * (bottom - top) / (hi - lo);
}

static void graph(int x, int y, int w, int h)
{
	fill(x, y, w, h, 0x1b222c);
	/* the clock's scale runs from the manager's lowest level to its highest (2400 to 1500 MHz before its levels are
	 * read); a line and a label in blue at each level, so that no rate the manager never sets is labelled */
	int lo = 1500, hi = 2400;
	if (nlevels > 0) {
		lo = hi = mhz[0];
		for (int i = 1; i < nlevels; i++) {
			lo = mhz[i] < lo ? mhz[i] : lo;
			hi = mhz[i] > hi ? mhz[i] : hi;
		}
		if (lo == hi) /* one level: a scale around it */
			lo -= 100, hi += 100;
	}
	/* the temperature's three lines, 80, 55 and 30 C, labelled in orange beside the clock's labels */
	static const char *temp_scale[3] = { "80 C", "55 C", "30 C" };
	for (int k = 0; k <= 2; k++) {
		int gy = y + 20 + k * (h - 40) / 2;
		fill(x + 20, gy, w - 40, 2, 0x2a3340);
		text(x + 30 + text_width(3, "2400 MHz") + 30, gy + (k == 2 ? -30 : 8), 3, temp_scale[k], 0xf5a623);
	}
	for (int i = 0; i < (nlevels > 0 ? nlevels : 2); i++) {
		int v = nlevels > 0 ? mhz[i] : (i ? lo : hi), gy = map(v, lo, hi, y + 20, y + h - 20);
		char l[16];
		snprintf(l, sizeof l, "%d MHz", v);
		fill(x + 20, gy, w - 40, 2, 0x2a3340);
		text(x + 30, gy + (v == lo ? -30 : 8), 3, l, 0x3fa9f5); /* below the line, the lowest one above it */
	}
	text(x + w - 420, y + 30, 3, "Clock", 0x3fa9f5);
	text(x + w - 250, y + 30, 3, "Temperature", 0xf5a623);
	for (int s = 0; s < 2; s++) {
		int prev = -1, prev_x = 0;
		for (int i = 0; i < nhist; i++) {
			int v = s ? hist_temp[i] : hist_mhz[i];
			if (v < 0) {
				prev = -1;
				continue;
			}
			int px = x + 20 + (HIST - nhist + i) * (w - 40) / (HIST - 1);
			int py = s ? map(v, 30000, 80000, y + 20, y + h - 20) : map(v, lo, hi, y + 20, y + h - 20);
			int a = prev < 0 ? py : prev, top = a < py ? a : py, bot = a < py ? py : a;
			unsigned col = s ? 0xf5a623 : 0x3fa9f5;
			if (prev >= 0)
				fill(prev_x, a - 2, px - prev_x, 5, col); /* level from the last point, then the step */
			fill(px - 2, top - 2, 5, bot - top + 5, col);
			prev = py;
			prev_x = px;
		}
	}
}

static void draw(void)
{
	char v[48], sub[64];
	fill(0, 0, W, H, 0x10141a); /* tests/regression/test_target.py front_panel() tells this panel by it */
	fill(0, 0, W, TITLE_H, 0x0a3d62);
	text(60, 27, 8, "Raspberry Pi 5 Power", 0xffffff);
	for (int d = 0; d < 40; d++) { /* the close X */
		int x0 = CLOSE_X + (TITLE_H - 40) / 2, y0 = (TITLE_H - 40) / 2;
		fill(x0 + d - 1, y0 + d - 1, 4, 4, close_pressed ? 0xe81123 : 0xffffff);
		fill(x0 + 39 - d - 1, y0 + d - 1, 4, 4, close_pressed ? 0xe81123 : 0xffffff);
	}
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
	snprintf(v, sizeof v, "Sample %d", sample);
	int sx = W - TITLE_H - 40 - text_width(5, v);
	text(sx, 40, 5, v, 0xbfd3e6);
	if (end_at > 0) { /* a panel that closes itself says when, so that its end is not taken for a crash */
		int left = (int)(end_at - now_s() + 0.999);
		snprintf(v, sizeof v, "Closes In %d:%02d", left / 60, left % 60);
		text(sx - 60 - text_width(5, v), 40, 5, v, left <= 60 ? 0xf5a623 : 0xbfd3e6);
	}

	int tw = (W - 120 - 60) / 3, th = 210, ty = TITLE_H + 20;
	snprintf(v, sizeof v, "%ld MHz", rate_hz / 1000000);
	snprintf(sub, sizeof sub, "Measured %ld MHz", measured_hz / 1000000);
	tile(60, ty, tw, th, "ARM CLOCK", v, sub, 0xe8edf3);
	snprintf(v, sizeof v, "%d.%03d V", volt_uv / 1000000, volt_uv / 1000 % 1000);
	tile(60 + tw + 30, ty, tw, th, "CORE VOLTAGE", v, "Read Only", 0xe8edf3);
	snprintf(v, sizeof v, "%d.%d C", temp_mc / 1000, temp_mc / 100 % 10);
	snprintf(sub, sizeof sub, "Levels Off At %d C", cap_off / 1000);
	tile(60 + 2 * (tw + 30), ty, tw, th, "TEMPERATURE", v, sub,
	     temp_mc >= cap_off ? 0xe5484d : temp_mc >= cap_on ? 0xf5a623 : 0xe8edf3);
	ty += th + 20;
	snprintf(v, sizeof v, "%d", fan);
	tile(60, ty, tw, th, "FAN", v, "Of 255", 0xe8edf3);
	snprintf(sub, sizeof sub, "Level %d%s", level, semi ? (controller_pid == getpid() ? " (This Panel)" : " (Other Client)") : "");
	tile(60 + tw + 30, ty, tw, th, "MODE", semi ? "Fixed" : "Auto", sub, 0xe8edf3);
	snprintf(v, sizeof v, "0x%x", throttled);
	snprintf(sub, sizeof sub, "Firmware %s", fw_state);
	tile(60 + 2 * (tw + 30), ty, tw, th, "THROTTLE", throttled ? v : "OK", sub, throttled ? 0xe5484d : 0x3ecf8e);
	ty += th + 20;

	/* CPU load bars */
	if (ncpu > 0 && load[0] >= 0) {
		int bw = (W - 120 - 30 * (ncpu - 1)) / ncpu;
		for (int i = 0; i < ncpu; i++) {
			int bx = 60 + i * (bw + 30);
			fill(bx, ty, bw, 50, 0x1b222c);
			fill(bx, ty, bw * load[i] / 100, 50, load[i] >= 80 ? 0xf5a623 : 0x3fa9f5);
			/* the name at the bar's left end, the load at its right end */
			snprintf(v, sizeof v, "CPU%d", i);
			text(bx + 15, ty + 12, 3, v, 0xffffff);
			snprintf(v, sizeof v, "Load %d", load[i]);
			text(bx + bw - 15 - text_width(3, v), ty + 12, 3, v, 0xffffff);
		}
	}
	ty += 70;
	graph(60, ty, W - 120, H - 190 - ty);

	for (int i = 0; i < nbuttons; i++) {
		const struct button *b = &buttons[i];
		int on = (b->cmd < 0 && !semi) || (semi && b->cmd == level);
		int off = b->cmd >= 0 && b->cmd < allowed_from;
		fill(b->x, b->y, b->w, b->h, i == pressed ? 0x2b6cb0 : on ? 0x3fa9f5 : 0x1b222c);
		int lw = text_width(6, b->label);
		text(b->x + (b->w - lw) / 2, b->y + (b->h - 42) / 2, 6, b->label, on ? 0x10141a : off ? 0x5a6676 : 0xe8edf3);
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
	text(60, H - 38, 3, line, 0xf5a623);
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
