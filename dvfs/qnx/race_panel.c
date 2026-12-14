/*
 * race_panel: a CPU race for the Pi 5 power demo. A full-screen QNX Screen application: a click on Start renders a
 * Mandelbrot image on every CPU (one worker thread per CPU, taking rows in turn), drawing it as the rows come in, with
 * a timer; at the end it shows "DONE" and the time taken. The work is fixed, so the time follows the CPU's clock: a test
 * that clicks Start and waits for DONE runs faster at 2400 MHz than at 1500 MHz.
 *
 *   race_panel [-iter N] [SECS]      runs until closed or killed, or for SECS seconds; N: iterations per pixel (default
 *                                    3000, the depth that sets how long a race takes)
 *
 * The clock shown is the DVFS manager's (rate_hz in /dev/dvfs_ext), read once a second by a thread of its own, so a
 * manager that stops answering never holds up the drawing; without a manager the clock reads "-".
 * Start during a race does nothing; after DONE it starts a new race from a blank image. The X in the title bar closes
 * the panel as in demo_panel: a press must start on it, and only a release on it closes.
 *
 * Build: make in dvfs/ (build/aarch64le/race_panel). host/ide-tests/RaceTest.sikuli is the OculiX test that runs a
 * race; dvfs/README.md says how to start one.
 */
#define _QNX_SOURCE
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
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
#define IMG_X 60 /* the image, left; the readouts and Start on the right */
#define IMG_Y 160
#define IMG_W 1180
#define IMG_H 860
#define COL_X 1320
#define START_X 1320
#define START_Y 820
#define START_W 540
#define START_H 200
#define MAXCPU 16

static uint32_t img[IMG_H][IMG_W];
static atomic_int next_row, rows_done;
static int iters = 3000, ncpu = 4;
static int running, finished, close_pressed, close_lit;
static double t_start, t_end;

static double now_s(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

/* The DVFS manager's clock, MHz; -1 unknown. */
static atomic_int clock_mhz = -1;
static void *clock_reader(void *arg)
{
	(void)arg;
	for (;;) {
		char b[4096];
		int mhz = -1, fd = open("/dev/dvfs_ext", O_RDONLY | O_CLOEXEC);
		if (fd >= 0) {
			ssize_t n = read(fd, b, sizeof b - 1);
			close(fd);
			if (n > 0) {
				b[n] = 0;
				char *p = strstr(b, "rate_hz ");
				if (p && (p == b || p[-1] == '\n')) {
					long hz = atol(p + 8);
					mhz = hz > 0 ? (int)(hz / 1000000) : -1;
				}
			}
		}
		atomic_store(&clock_mhz, mhz);
		sleep(1);
	}
	return NULL;
}

/* A colour for an escape count: a dark blue to cyan to white ramp; inside the set, near black. */
static uint32_t shade(int n)
{
	if (n >= iters)
		return 0xff0b0f16; /* in memory B, G, R, A: alpha set, as panel_draw.h's fill() writes */
	float t = (float)n / 64.0f;
	t = t - (int)t;
	unsigned r = (unsigned)(20 + 60 * t), g = (unsigned)(60 + 150 * t), b = (unsigned)(120 + 135 * t);
	return 0xffu << 24 | r << 16 | g << 8 | b;
}

/* A worker: takes the next row until none are left. The view is the whole set, so most rows have deep points. */
static void *worker(void *arg)
{
	(void)arg;
	for (;;) {
		int y = atomic_fetch_add(&next_row, 1);
		if (y >= IMG_H)
			break;
		double ci = -1.25 + 2.5 * y / (IMG_H - 1);
		for (int x = 0; x < IMG_W; x++) {
			double cr = -2.2 + 3.2 * x / (IMG_W - 1), zr = 0, zi = 0;
			int n = 0;
			while (n < iters && zr * zr + zi * zi < 4.0) {
				double t = zr * zr - zi * zi + cr;
				zi = 2 * zr * zi + ci;
				zr = t;
				n++;
			}
			img[y][x] = shade(n);
		}
		atomic_fetch_add(&rows_done, 1);
	}
	return NULL;
}

static void start_race(void)
{
	for (int y = 0; y < IMG_H; y++) /* a blank image: opaque black */
		for (int x = 0; x < IMG_W; x++)
			img[y][x] = 0xff000000;
	atomic_store(&next_row, 0);
	atomic_store(&rows_done, 0);
	running = 1;
	finished = 0;
	t_start = now_s();
	for (int i = 0; i < ncpu; i++) {
		pthread_t t;
		pthread_create(&t, NULL, worker, NULL);
		pthread_detach(t);
	}
}

static void draw(void)
{
	char buf[64];
	if (!layer_restore()) { /* the parts that never change, drawn once */
		fill(0, 0, W, H, 0x141a22);
		title_bar(TITLE_H, 0);
		text(60, 27, 8, "OpticNerve CPU Race", 0xffffff);
		snprintf(buf, sizeof buf, "Mandelbrot on %d CPUs", ncpu);
		text_r(CLOSE_X - 40, 38, 3, buf, 0x7fe0a0);
		text_r(CLOSE_X - 40, 72, 3, "A QNX Screen Application", 0x7fe0a0);
		text(COL_X, 170, 5, "Time", 0x9fb3c8);
		text(COL_X, 430, 5, "Clock", 0x9fb3c8);
		text(COL_X, 620, 5, "Progress", 0x9fb3c8);
		layer_save();
	}
	for (int y = 0; y < IMG_H; y++) /* the image as far as it is done (rows not yet done are black) */
		memcpy(fb + (size_t)(IMG_Y + y) * stride + (size_t)IMG_X * 4, img[y], IMG_W * 4);
	double t = running ? now_s() - t_start : finished ? t_end - t_start : 0;
	snprintf(buf, sizeof buf, "%.1f s", t);
	text(COL_X, 240, 10, buf, finished ? 0x4cd964 : 0xffffff); /* 10: the largest size with "." and "s" */
	int mhz = atomic_load(&clock_mhz);
	snprintf(buf, sizeof buf, mhz > 0 ? "%d MHz" : "-", mhz);
	text(COL_X, 500, 8, buf, 0x3daee9);
	int done = atomic_load(&rows_done);
	rrect(COL_X, 690, START_W, 40, 8, 0x0f1720, 0x0f1720, 1);
	if (done)
		rrect(COL_X, 690, START_W * done / IMG_H, 40, 8, 0x3daee9, 0x3daee9, 1);
	if (finished) {
		pill(START_X, START_Y, START_W, START_H, 0x2a9d8f, 0);
		text_c(START_X + START_W / 2, START_Y + 55, 10, "DONE", 0xffffff);
	} else
		pill(START_X, START_Y, START_W, START_H, running ? 0x5a6778 : 0x3a86ff, 0);
	if (!finished)
		text_c(START_X + START_W / 2, START_Y + 55, 10, running ? "Racing" : "Start", 0xffffff);
	if (close_lit)
		close_button(TITLE_H, 1);
}

int main(int argc, char **argv)
{
	int secs = 0;
	for (int i = 1; i < argc; i++)
		if (strcmp(argv[i], "-iter") == 0 && i + 1 < argc)
			iters = atoi(argv[++i]);
		else
			secs = atoi(argv[i]);
	long n = sysconf(_SC_NPROCESSORS_ONLN);
	ncpu = n > 0 && n <= MAXCPU ? (int)n : 4;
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
	screen_set_window_property_cv(win, SCREEN_PROPERTY_ID_STRING, 16, "opticnerve-race");
	if (screen_create_window_buffers(win, 2) != 0) {
		perror("buffers");
		return 1;
	}
	screen_buffer_t bufs[2];
	screen_get_window_property_pv(win, SCREEN_PROPERTY_RENDER_BUFFERS, (void **)bufs);
	int back = 0, dirty[4] = { 0, 0, W, H };
	for (int y = 0; y < IMG_H; y++)
		for (int x = 0; x < IMG_W; x++)
			img[y][x] = 0xff000000;
	pthread_t rt;
	pthread_create(&rt, NULL, clock_reader, NULL);
	pthread_detach(rt);

	screen_event_t ev;
	screen_create_event(&ev);
	double t0 = now_s();
	int last_buttons = 0, pressed_start = 0, closed = 0;
	while (!closed && (!secs || now_s() - t0 < secs)) {
		/* redraw 10 times a second while racing (the image grows, the timer runs), else twice a second (the clock) */
		if (screen_get_event(ctx, ev, running ? 100000000ull : 500000000ull) != 0)
			break;
		int type = SCREEN_EVENT_NONE;
		screen_get_event_property_iv(ev, SCREEN_PROPERTY_TYPE, &type);
		if (type == SCREEN_EVENT_POINTER) {
			int p[2] = { 0, 0 }, buttons = 0;
			screen_get_event_property_iv(ev, SCREEN_PROPERTY_SOURCE_POSITION, p);
			screen_get_event_property_iv(ev, SCREEN_PROPERTY_BUTTONS, &buttons);
			int was_down = last_buttons & SCREEN_LEFT_MOUSE_BUTTON, down = buttons & SCREEN_LEFT_MOUSE_BUTTON;
			last_buttons = buttons;
			int in_close = p[0] >= CLOSE_X && p[0] < W && p[1] >= 0 && p[1] < TITLE_H;
			int in_start = p[0] >= START_X && p[0] < START_X + START_W && p[1] >= START_Y && p[1] < START_Y + START_H;
			if (down && !was_down) {
				if (in_close)
					close_pressed = close_lit = 1;
				else if (in_start)
					pressed_start = 1;
			} else if (down && close_pressed)
				close_lit = in_close;
			else if (!down && was_down) { /* acts on release, as a button does */
				if (close_pressed && in_close) {
					printf("closed from the panel\n");
					closed = 1;
				} else if (pressed_start && in_start && !running)
					start_race();
				close_pressed = close_lit = pressed_start = 0;
			}
		}
		if (running && atomic_load(&rows_done) >= IMG_H) {
			t_end = now_s();
			running = 0;
			finished = 1;
			printf("done in %.2f s at %d MHz\n", t_end - t_start, atomic_load(&clock_mhz));
			fflush(stdout);
		}
		screen_get_buffer_property_pv(bufs[back], SCREEN_PROPERTY_POINTER, (void **)&fb);
		screen_get_buffer_property_iv(bufs[back], SCREEN_PROPERTY_STRIDE, &stride);
		draw();
		screen_post_window(win, bufs[back], 1, dirty, 0);
		back ^= 1;
	}
	screen_destroy_window(win);
	screen_destroy_context(ctx);
	return 0;
}
