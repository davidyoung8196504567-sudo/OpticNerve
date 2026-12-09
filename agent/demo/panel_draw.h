/* panel_draw.h: the font and the drawing helpers shared by the demo panel and the launcher panel. Included once, by
 * one .c file each (the definitions are static). The including file defines _QNX_SOURCE and includes
 * <stddef.h>/<string.h> first.
 *
 * Text is drawn with anti-aliased Roboto glyphs, rendered from the font file on the build host by
 * host/tools/make_panel_font.py into panel_font_roboto.h, so the panels need no font library on the target and draw
 * the same pixels every time. Roboto is a font of the QNX quick-start image's own, so the panels match the image's
 * look, and it read best by OCR of the fonts tried (Inter, and the 5x7 font used before). */
#ifndef PANEL_DRAW_H
#define PANEL_DRAW_H

struct pf_glyph {
	short adv, x, y, w, h; /* advance; ink box from the pen (x) and from the top of the capitals (y) */
	unsigned off;          /* the ink's first byte in PF_ALPHA, w x h coverage values row by row */
};
struct pf_size {
	int scale;
	const struct pf_glyph *g; /* one per PF_CHARS */
};
#include "panel_font_roboto.h"

static unsigned char *fb;
static int stride, W, H;

static void fill(int x, int y, int w, int h, unsigned rgb)
{
	for (int j = y; j < y + h && j < H; j++)
		for (int i = x; i < x + w && i < W; i++) {
			unsigned char *p = fb + (size_t)j * stride + (size_t)i * 4;
			p[0] = rgb & 0xff; /* B, G, R, A in memory */
			p[1] = (rgb >> 8) & 0xff;
			p[2] = (rgb >> 16) & 0xff;
			p[3] = 0xff;
		}
}

/* The glyphs for `scale`: the size whose capitals are 7 x scale pixels high; for a scale not rendered, the largest
 * rendered one below it (the smallest for a scale below that). The largest size has ink for digits and minus only. */
static const struct pf_glyph *glyphs(int scale)
{
	const struct pf_glyph *g = PF_SIZES[0].g;
	for (size_t i = 0; i < sizeof(PF_SIZES) / sizeof(PF_SIZES[0]); i++)
		if (PF_SIZES[i].scale <= scale)
			g = PF_SIZES[i].g;
	return g;
}

static const struct pf_glyph *glyph(const struct pf_glyph *g, char c)
{
	const char *at = c ? strchr(PF_CHARS, c) : NULL;
	return &g[at ? at - PF_CHARS : 0]; /* unknown characters as space */
}

/* Width in pixels of s at `scale`, from the first pen position to the last letter's advance. */
static int text_width(int scale, const char *s)
{
	const struct pf_glyph *g = glyphs(scale);
	int w = 0;
	for (; *s; s++)
		w += glyph(g, *s)->adv;
	return w;
}

/* Draws text with the top of its capitals at y and its first pen position at x, the capitals 7 x scale pixels high,
 * blending the glyphs' coverage over what is already there. */
static void text(int x, int y, int scale, const char *s, unsigned rgb)
{
	const struct pf_glyph *g = glyphs(scale);
	const unsigned c[3] = { rgb & 0xff, (rgb >> 8) & 0xff, (rgb >> 16) & 0xff }; /* B, G, R as in memory */
	for (; *s; s++) {
		const struct pf_glyph *q = glyph(g, *s);
		const unsigned char *a = PF_ALPHA + q->off;
		for (int j = 0; j < q->h; j++) {
			int py = y + q->y + j;
			if (py < 0 || py >= H)
				continue;
			for (int i = 0; i < q->w; i++) {
				int px = x + q->x + i;
				unsigned k = a[j * q->w + i];
				if (!k || px < 0 || px >= W)
					continue;
				unsigned char *p = fb + (size_t)py * stride + (size_t)px * 4;
				for (int n = 0; n < 3; n++)
					p[n] = (unsigned char)((c[n] * k + p[n] * (255 - k) + 127) / 255);
				p[3] = 0xff;
			}
		}
		x += q->adv;
	}
}

/* ---- shapes: anti-aliased, blended by coverage, so the panels can have rounded cards, soft shadows, gauges and
 * lines without a drawing library on the target (David, 2026-12-09: the panels made over for the demo reel). A
 * pixel's coverage comes from its centre's signed distance to the shape (negative inside), clamped to 0..1 over one
 * pixel. All `static inline`: each panel uses its own subset. Needs -lm. ---- */
#include <math.h>

static inline float clamp01(float v)
{
	return v < 0 ? 0 : v > 1 ? 1 : v;
}

/* Blends rgb over the pixel at x,y with opacity a (0..1); off-screen pixels are left alone. */
static inline void blend(int x, int y, unsigned rgb, float a)
{
	if (x < 0 || y < 0 || x >= W || y >= H || a <= 0)
		return;
	unsigned k = (unsigned)(clamp01(a) * 255 + 0.5f);
	unsigned char *p = fb + (size_t)y * stride + (size_t)x * 4;
	const unsigned c[3] = { rgb & 0xff, (rgb >> 8) & 0xff, (rgb >> 16) & 0xff };
	for (int n = 0; n < 3; n++)
		p[n] = (unsigned char)((c[n] * k + p[n] * (255 - k) + 127) / 255);
	p[3] = 0xff;
}

/* The colour between a and b at t (0 a, 1 b). */
static inline unsigned mix(unsigned a, unsigned b, float t)
{
	t = clamp01(t);
	unsigned r = 0;
	for (int s = 0; s <= 16; s += 8) {
		float ca = (a >> s) & 0xff, cb = (b >> s) & 0xff;
		r |= (unsigned)(ca + (cb - ca) * t + 0.5f) << s;
	}
	return r;
}

/* Signed distance from the point px,py to the rounded rectangle x,y w x h with corner radius r. */
static inline float rr_dist(float px, float py, float x, float y, float w, float h, float r)
{
	float dx = fabsf(px - (x + w / 2)) - (w / 2 - r), dy = fabsf(py - (y + h / 2)) - (h / 2 - r);
	float ax = dx > 0 ? dx : 0, ay = dy > 0 ? dy : 0, in = dx > dy ? dx : dy;
	return sqrtf(ax * ax + ay * ay) + (in < 0 ? in : 0) - r;
}

/* A rounded rectangle filled with a vertical gradient from `top` to `bot` (the same colour: flat), at opacity a. */
static inline void rrect(int x, int y, int w, int h, int r, unsigned top, unsigned bot, float a)
{
	for (int j = y; j < y + h; j++) {
		unsigned c = top == bot ? top : mix(top, bot, (j - y + 0.5f) / h);
		for (int i = x; i < x + w; i++) {
			float d = rr_dist(i + 0.5f, j + 0.5f, x, y, w, h, r);
			if (d < 0.5f)
				blend(i, j, c, a * clamp01(0.5f - d));
		}
	}
}

/* The border of that rounded rectangle, `th` pixels wide inside its edge. */
static inline void rrect_border(int x, int y, int w, int h, int r, float th, unsigned rgb, float a)
{
	for (int j = y; j < y + h; j++)
		for (int i = x; i < x + w; i++) {
			float d = rr_dist(i + 0.5f, j + 0.5f, x, y, w, h, r);
			if (d > 0.5f || d < -th - 0.5f)
				continue;
			blend(i, j, rgb, a * clamp01(th / 2 + 0.5f - fabsf(d + th / 2)));
		}
}

/* A soft shadow under that rounded rectangle: `spread` pixels of falloff around it, shifted down by dy. The card
 * is drawn over it afterwards. */
static inline void shadow(int x, int y, int w, int h, int r, int spread, int dy, unsigned rgb, float a)
{
	for (int j = y + dy - spread; j < y + dy + h + spread; j++)
		for (int i = x - spread; i < x + w + spread; i++) {
			float d = rr_dist(i + 0.5f, j + 0.5f, x, y + dy, w, h, r);
			if (d >= spread)
				continue;
			float t = d <= 0 ? 1 : 1 - d / spread;
			blend(i, j, rgb, a * t * t);
		}
}

/* A filled disc, and a ring `th` wide centred on radius r. */
static inline void disc(int cx, int cy, float r, unsigned rgb, float a)
{
	for (int j = (int)(cy - r - 1); j <= cy + r + 1; j++)
		for (int i = (int)(cx - r - 1); i <= cx + r + 1; i++) {
			float dx = i + 0.5f - cx, dy = j + 0.5f - cy, d = sqrtf(dx * dx + dy * dy) - r;
			if (d < 0.5f)
				blend(i, j, rgb, a * clamp01(0.5f - d));
		}
}
static inline void ring_aa(int cx, int cy, float r, float th, unsigned rgb, float a)
{
	for (int j = (int)(cy - r - th); j <= cy + r + th; j++)
		for (int i = (int)(cx - r - th); i <= cx + r + th; i++) {
			float dx = i + 0.5f - cx, dy = j + 0.5f - cy, d = fabsf(sqrtf(dx * dx + dy * dy) - r);
			if (d < th / 2 + 0.5f)
				blend(i, j, rgb, a * clamp01(th / 2 + 0.5f - d));
		}
}

/* An arc of that ring from angle a0 to a1 (radians, clockwise on the screen, 0 to the right; a0 < a1), with round
 * ends; its colour runs from c0 at a0 to c1 at a1, at opacity a. */
static inline void arc_aa(int cx, int cy, float r, float th, float a0, float a1, unsigned c0, unsigned c1, float a)
{
	for (int j = (int)(cy - r - th); j <= cy + r + th; j++)
		for (int i = (int)(cx - r - th); i <= cx + r + th; i++) {
			float dx = i + 0.5f - cx, dy = j + 0.5f - cy, d = fabsf(sqrtf(dx * dx + dy * dy) - r);
			if (d >= th / 2 + 0.5f)
				continue;
			float ang = atan2f(dy, dx);
			while (ang < a0)
				ang += 2 * (float)M_PI;
			if (ang <= a1)
				blend(i, j, mix(c0, c1, (ang - a0) / (a1 - a0)), a * clamp01(th / 2 + 0.5f - d));
		}
	disc(cx + (int)(r * cosf(a0)), cy + (int)(r * sinf(a0)), th / 2, c0, a);
	disc(cx + (int)(r * cosf(a1)), cy + (int)(r * sinf(a1)), th / 2, c1, a);
}

/* A line from x0,y0 to x1,y1, `th` wide, with round ends. */
static inline void line_aa(float x0, float y0, float x1, float y1, float th, unsigned rgb, float a)
{
	float vx = x1 - x0, vy = y1 - y0, len2 = vx * vx + vy * vy, m = th / 2 + 1;
	int lx = (int)(fminf(x0, x1) - m), hx = (int)(fmaxf(x0, x1) + m), ly = (int)(fminf(y0, y1) - m), hy = (int)(fmaxf(y0, y1) + m);
	for (int j = ly; j <= hy; j++)
		for (int i = lx; i <= hx; i++) {
			float px = i + 0.5f - x0, py = j + 0.5f - y0, t = len2 > 0 ? clamp01((px * vx + py * vy) / len2) : 0;
			float dx = px - t * vx, dy = py - t * vy, d = sqrtf(dx * dx + dy * dy);
			if (d < th / 2 + 0.5f)
				blend(i, j, rgb, a * clamp01(th / 2 + 0.5f - d));
		}
}

/* A glow: a band `spread` wide around that ring (outside and inside it), fading with the distance from it; one
 * pass, cheap enough to draw every frame. */
static inline void glow_ring(int cx, int cy, float r, float th, float spread, unsigned rgb, float a)
{
	for (int j = (int)(cy - r - th - spread); j <= cy + r + th + spread; j++)
		for (int i = (int)(cx - r - th - spread); i <= cx + r + th + spread; i++) {
			float dx = i + 0.5f - cx, dy = j + 0.5f - cy, d = fabsf(sqrtf(dx * dx + dy * dy) - r) - th / 2;
			if (d < spread) {
				float t = d <= 0 ? 1 : 1 - d / spread;
				blend(i, j, rgb, a * t * t);
			}
		}
}

/* A glossy lamp: a disc of rgb, darker towards its rim, a highlight up and left of its centre (the centre itself
 * keeps the lamp's colour: tests read it), and a glow around it. */
static inline void lamp(int cx, int cy, float r, unsigned rgb)
{
	glow_ring(cx, cy, r, 0, 30, rgb, 0.3f);
	for (int j = (int)(cy - r - 1); j <= cy + r + 1; j++)
		for (int i = (int)(cx - r - 1); i <= cx + r + 1; i++) {
			float dx = i + 0.5f - cx, dy = j + 0.5f - cy, dist = sqrtf(dx * dx + dy * dy), d = dist - r;
			if (d >= 0.5f)
				continue;
			blend(i, j, mix(rgb, mix(rgb, 0x000000, 0.55f), dist / r), clamp01(0.5f - d));
		}
	glow_ring(cx - (int)(r * 0.38f), cy - (int)(r * 0.38f), 0, 0, r * 0.3f, 0xffffff, 0.5f);
	disc(cx - (int)(r * 0.38f), cy - (int)(r * 0.38f), r * 0.17f, 0xffffff, 0.85f);
	ring_aa(cx, cy, r, 2.5f, 0x000000, 0.5f);
}

/* ---- a layer: a copy of the frame's parts that do not change, drawn once and copied in to start each frame
 * (the shapes above cost too much to draw ten times a second). The buffers a panel draws into have one stride. ---- */

static unsigned char *layer;

static inline void layer_save(void)
{
	if (!layer)
		layer = malloc((size_t)stride * H);
	if (layer)
		memcpy(layer, fb, (size_t)stride * H);
}
/* Copies the layer in; 0 when there is none yet (draw it, then layer_save). */
static inline int layer_restore(void)
{
	if (!layer)
		return 0;
	memcpy(fb, layer, (size_t)stride * H);
	return 1;
}
static inline void layer_drop(void)
{
	free(layer);
	layer = NULL;
}

/* ---- the panels' common parts ---- */

#define CARD_R 22
#define EDGE 0x3a4658
#define CLOSE_BTN 56 /* the close button drawn in the title bar's TITLE_H square (the whole square still takes the press) */

/* A card: a shadow, a rounded rectangle shaded a little lighter at the top, a border and a highlight along the top. */
static inline void card(int x, int y, int w, int h, int r, unsigned fill)
{
	shadow(x, y, w, h, r, 12, 6, 0x000000, 0.45f);
	rrect(x, y, w, h, r, mix(fill, 0xffffff, 0.05f), fill, 1);
	rrect_border(x, y, w, h, r, 2, EDGE, 1);
	rrect(x + r / 2, y + 2, w - r, 3, 1, 0xffffff, 0xffffff, 0.07f);
}

/* A pill button of colour rgb, raised (lighter at the top, a highlight) or pressed (flat and darker). */
static inline void pill(int x, int y, int w, int h, unsigned rgb, int pressed)
{
	int r = h / 2;
	if (!pressed) {
		shadow(x, y, w, h, r, 10, 6, 0x000000, 0.45f);
		rrect(x, y, w, h, r, mix(rgb, 0xffffff, 0.18f), rgb, 1);
		rrect_border(x, y, w, h, r, 2, 0xffffff, 0.3f);
		rrect(x + 8, y + 4, w - 16, h / 3, h / 6, 0xffffff, 0xffffff, 0.16f);
	} else {
		rrect(x, y, w, h, r, mix(rgb, 0x000000, 0.35f), mix(rgb, 0x000000, 0.35f), 1);
		rrect_border(x, y, w, h, r, 2, 0x000000, 0.4f);
	}
}

/* The title bar: flat 0x0a3d62 (tests read it at (1500, 30)), an accent line along its bottom and a shadow below,
 * and the close button at its right end, lit when `lit`. The title bar is TITLE_H high; the X's strokes are the
 * ones the old panels drew, in a rounded red button. */
static inline void close_button(int title_h, int lit);
static inline void title_bar(int title_h, int lit)
{
	fill(0, 0, W, title_h, 0x0a3d62);
	fill(0, title_h - 2, W, 2, 0x2a8ad6);
	for (int k = 0; k < 10; k++) { /* the shadow below: ten rows fading out */
		float t = 1 - k / 10.0f;
		for (int i = 0; i < W; i++)
			blend(i, title_h + k, 0x000000, 0.35f * t * t);
	}
	close_button(title_h, lit);
}

/* The close button alone, over a title bar already drawn (a layer's): lit while pressed. */
static inline void close_button(int title_h, int lit)
{
	int bx = W - title_h + (title_h - CLOSE_BTN) / 2, by = (title_h - CLOSE_BTN) / 2;
	rrect(bx, by, CLOSE_BTN, CLOSE_BTN, 12, lit ? 0xff8a80 : 0xff6b60, lit ? 0xe8362a : 0xd62f24, 1);
	rrect_border(bx, by, CLOSE_BTN, CLOSE_BTN, 12, 1.5f, 0xffffff, 0.25f);
	line_aa(bx + 15, by + 15, bx + CLOSE_BTN - 15, by + CLOSE_BTN - 15, 5, 0xffffff, 1);
	line_aa(bx + CLOSE_BTN - 15, by + 15, bx + 15, by + CLOSE_BTN - 15, 5, 0xffffff, 1);
}

/* Text centred on cx, and text ending at xr. */
static inline void text_c(int cx, int y, int scale, const char *s, unsigned rgb)
{
	text(cx - text_width(scale, s) / 2, y, scale, s, rgb);
}
static inline void text_r(int xr, int y, int scale, const char *s, unsigned rgb)
{
	text(xr - text_width(scale, s), y, scale, s, rgb);
}

#endif
