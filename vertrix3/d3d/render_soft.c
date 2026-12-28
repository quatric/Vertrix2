/* The Direct3D 9 fixed-function pipeline on the CPU: transform and lighting, near-plane clipping,
 * culling, perspective-correct triangle rasterization with Direct3D's integer pixel centers and
 * top-left rule, texture stages, alpha test, stencil, depth test and blending. The reference the
 * Wii renderer is compared against. */

#include "render_vertex.h"
#include "runtime.h"

#include <pthread.h>
#include <string.h>
#if defined(__SWITCH__)
#include <switch.h>
#elif defined(__WIIU__)
#include <coreinit/core.h>
#include <coreinit/thread.h>
#elif !defined(_WIN32)
#include <unistd.h>
#endif

/* A draw's pixels are shared out over the processor's cores in bands of eight rows. Each pixel
 * belongs to one thread, which takes the triangles in the draw's order, so the picture is the same
 * as one thread's. */
#define BAND_SHIFT 3
#define MAX_THREADS 4
#ifndef V3_PARALLEL_PIXELS
#define V3_PARALLEL_PIXELS 4096 /* a smaller draw is not worth waking the threads for */
#endif

/* A triangle ready to rasterize: its corners and the pixels it may cover. */
typedef struct
{
    Out a, b, c;
    const Out *flat;
    int32_t minx, maxx, miny, maxy;
    float inv_area;
    int tl0, tl1, tl2;
} Triangle;

typedef struct
{
    V3Renderer base;
    uint32_t width, height;
    uint32_t *color;
    float *depth;
    uint8_t *stencil;
    Out *out;
    uint32_t out_capacity;
    Triangle *triangles;
    uint32_t triangle_count, triangle_capacity;
    uint64_t pixels; /* the bounding boxes of the triangles, added up */
} Soft;

static void soft_begin(V3Renderer *r, uint32_t width, uint32_t height)
{
    Soft *s = (Soft *)r;
    if (s->width != width || s->height != height)
    {
        free(s->color);
        free(s->depth);
        free(s->stencil);
        s->width = width;
        s->height = height;
        s->color = calloc((size_t)width * height, 4);
        s->depth = calloc((size_t)width * height, sizeof(float));
        s->stencil = calloc((size_t)width * height, 1);
    }
}

static void soft_clear(V3Renderer *r, const V3RenderState *st, uint32_t flags, uint32_t color,
                       float z, uint32_t stencil)
{
    Soft *s = (Soft *)r;
    const uint32_t x0 = st->viewport.x, y0 = st->viewport.y;
    uint32_t x1 = x0 + st->viewport.width, y1 = y0 + st->viewport.height;
    if (x1 > s->width)
        x1 = s->width;
    if (y1 > s->height)
        y1 = s->height;
    if (x1 <= x0)
    {
        return;
    }
    /* One buffer at a time, so that each loop is a plain fill. */
    const uint32_t n = x1 - x0;
    for (uint32_t y = y0; y < y1; ++y)
    {
        const size_t at = (size_t)y * s->width + x0;
        for (uint32_t x = 0; (flags & 1) && x < n; ++x)
        {
            s->color[at + x] = color;
        }
        for (uint32_t x = 0; (flags & 2) && x < n; ++x)
        {
            s->depth[at + x] = z;
        }
        if (flags & 4)
        {
            memset(s->stencil + at, (uint8_t)stencil, n);
        }
    }
}

/* --- pixels ------------------------------------------------------------------------------- */

static int compare(uint32_t func, float a, float b)
{
    switch (func)
    {
        case 1:
            return 0;
        case 2:
            return a < b;
        case 3:
            return a == b;
        case 4:
            return a <= b;
        case 5:
            return a > b;
        case 6:
            return a != b;
        case 7:
            return a >= b;
        default:
            return 1;
    }
}

static int wrap(int i, int n, uint32_t mode)
{
    if ((unsigned)i < (unsigned)n)
    {
        return i; /* every mode; spares the modulo, which the 3DS does in software */
    }
    switch (mode)
    {
        case 2: /* mirror */
        {
            const int period = 2 * n;
            int m = i % period;
            if (m < 0)
                m += period;
            return m < n ? m : period - 1 - m;
        }
        case 3: /* clamp */
        case 4: /* border (as clamp) */
        case 5:
            return i < 0 ? 0 : i >= n ? n - 1 : i;
        default:
        {
            int m = i % n;
            return m < 0 ? m + n : m;
        }
    }
}

/* v3_texel, with the two formats the game draws from read in place. */
static inline uint32_t texel(const V3Texture *t, uint32_t x, uint32_t y)
{
    if (t->format == V3_FMT_A8R8G8B8)
    {
        return v3_r32(t->pixels + y * t->pitch + 4 * x);
    }
    if (t->format == V3_FMT_X8R8G8B8)
    {
        return v3_r32(t->pixels + y * t->pitch + 4 * x) | 0xff000000u;
    }
    return v3_texel(t, x, y);
}

static void sample(const V3Texture *t, const uint32_t *sampler, float u, float v, float *out)
{
    const int w = (int)t->width, h = (int)t->height;
    const uint32_t au = sampler[1], av = sampler[2];
    const int linear = sampler[5] >= 2 || sampler[6] >= 2;
    if (!linear)
    {
        const int x = wrap((int)floorf(u * (float)w), w, au);
        const int y = wrap((int)floorf(v * (float)h), h, av);
        unpack(texel(t, (uint32_t)x, (uint32_t)y), out);
        return;
    }
    const float fu = u * (float)w - 0.5f, fv = v * (float)h - 0.5f;
    const int x0 = (int)floorf(fu), y0 = (int)floorf(fv);
    const float ax = fu - (float)x0, ay = fv - (float)y0;
    const uint32_t left = (uint32_t)wrap(x0, w, au), right = (uint32_t)wrap(x0 + 1, w, au);
    const uint32_t upper = (uint32_t)wrap(y0, h, av), lower = (uint32_t)wrap(y0 + 1, h, av);
    float c00[4], c10[4], c01[4], c11[4];
    unpack(texel(t, left, upper), c00);
    unpack(texel(t, right, upper), c10);
    unpack(texel(t, left, lower), c01);
    unpack(texel(t, right, lower), c11);
    for (unsigned k = 0; k < 4; ++k)
    {
        const float top = c00[k] + (c10[k] - c00[k]) * ax;
        const float bottom = c01[k] + (c11[k] - c01[k]) * ax;
        out[k] = top + (bottom - top) * ay;
    }
}

/* The argument's value: the source itself, or `out` when a modifier changes it. */
static inline const float *argument(uint32_t arg, const float *diffuse, const float *current,
                                    const float *texture, const float *factor,
                                    const float *specular, const float *temp, float *out)
{
    const float *src;
    switch (arg & 7)
    {
        case 0:
            src = diffuse;
            break;
        case 1:
            src = current;
            break;
        case 2:
            src = texture;
            break;
        case 4:
            src = specular;
            break;
        case 5:
            src = temp;
            break;
        default: /* 3: the texture factor */
            src = factor;
            break;
    }
    if (!(arg & 0x30))
    {
        return src;
    }
    for (unsigned k = 0; k < 4; ++k)
    {
        out[k] = src[k];
    }
    if (arg & 0x20) /* ALPHAREPLICATE */
    {
        out[0] = out[1] = out[2] = out[3];
    }
    if (arg & 0x10) /* COMPLEMENT */
    {
        for (unsigned k = 0; k < 4; ++k)
        {
            out[k] = 1.0f - out[k];
        }
    }
    return out;
}

static inline float op(uint32_t operation, unsigned k, const float *a1, const float *a2,
                       const float *a0, const float *diffuse, const float *texture,
                       const float *factor, const float *current)
{
    switch (operation)
    {
        case 2:
            return a1[k];
        case 3:
            return a2[k];
        case 4:
            return a1[k] * a2[k];
        case 5:
            return 2.0f * a1[k] * a2[k];
        case 6:
            return 4.0f * a1[k] * a2[k];
        case 7:
            return a1[k] + a2[k];
        case 8:
            return a1[k] + a2[k] - 0.5f;
        case 9:
            return 2.0f * (a1[k] + a2[k] - 0.5f);
        case 10:
            return a1[k] - a2[k];
        case 11:
            return a1[k] + a2[k] - a1[k] * a2[k];
        case 12:
            return a1[k] * diffuse[3] + a2[k] * (1.0f - diffuse[3]);
        case 13:
            return a1[k] * texture[3] + a2[k] * (1.0f - texture[3]);
        case 14:
            return a1[k] * factor[3] + a2[k] * (1.0f - factor[3]);
        case 15:
            return a1[k] + a2[k] * (1.0f - texture[3]);
        case 16:
            return a1[k] * current[3] + a2[k] * (1.0f - current[3]);
        case 18:
            return k < 3 ? a1[k] + a1[3] * a2[k] : a1[k];
        case 19:
            return k < 3 ? a1[k] * a2[k] + a1[3] : a1[k];
        case 20:
            return k < 3 ? (1.0f - a1[3]) * a2[k] + a1[k] : a1[k];
        case 21:
            return k < 3 ? (1.0f - a1[k]) * a2[k] + a1[3] : a1[k];
        case 24:
        {
            const float d =
                4.0f * ((a1[0] - 0.5f) * (a2[0] - 0.5f) + (a1[1] - 0.5f) * (a2[1] - 0.5f) +
                        (a1[2] - 0.5f) * (a2[2] - 0.5f));
            return d;
        }
        case 25:
            return a0[k] + a1[k] * a2[k];
        case 26:
            return a0[k] * a1[k] + (1.0f - a0[k]) * a2[k];
        default:
            return a1[k];
    }
}

static void blend_factor(uint32_t f, const float *src, const float *dst, float *out)
{
#define EACH(value)                                                                                \
    for (unsigned k = 0; k < 4; ++k)                                                               \
    {                                                                                              \
        out[k] = (value);                                                                          \
    }                                                                                              \
    break
    switch (f)
    {
        case 1:
            EACH(0.0f);
        case 3:
            EACH(src[k]);
        case 4:
            EACH(1.0f - src[k]);
        case 5:
            EACH(src[3]);
        case 6:
            EACH(1.0f - src[3]);
        case 7:
            EACH(dst[3]);
        case 8:
            EACH(1.0f - dst[3]);
        case 9:
            EACH(dst[k]);
        case 10:
            EACH(1.0f - dst[k]);
        case 11:
        {
            const float a = src[3] < 1.0f - dst[3] ? src[3] : 1.0f - dst[3];
            EACH(k < 3 ? a : 1.0f);
        }
        default: /* 2: one */
            EACH(1.0f);
    }
#undef EACH
}

/* The stencil operation `operation` (D3DSTENCILOP) applied to the value `value`. */
static uint32_t stencil_op(uint32_t operation, uint32_t value, uint32_t ref)
{
    switch (operation)
    {
        case 2: /* ZERO */
            return 0;
        case 3: /* REPLACE */
            return ref;
        case 4: /* INCRSAT */
            return value < 255 ? value + 1 : 255;
        case 5: /* DECRSAT */
            return value ? value - 1 : 0;
        case 6: /* INVERT */
            return ~value;
        case 7: /* INCR */
            return value + 1;
        case 8: /* DECR */
            return value - 1;
        default: /* KEEP */
            return value;
    }
}

/* Whether the draw tests the stencil (V3_NO_STENCIL=1 ignores it, to compare). */
static int stencil_on(const uint32_t *rs)
{
    static int disabled = -1;
    if (disabled < 0)
    {
        const char *e = getenv("V3_NO_STENCIL");
        disabled = e && *e == '1';
    }
    return rs[52] && !disabled;
}

static void shade(Soft *s, const V3RenderState *st, unsigned texture_sets, uint32_t x, uint32_t y,
                  float z, const float *color, const float *spec, const float *u, const float *v)
{
    const uint32_t *rs = st->render;
    const size_t at = (size_t)y * s->width + x;
    const int depth_pass = !rs[7] || compare(rs[23], z, s->depth[at]);
    const int stencil = stencil_on(rs);
    if (!depth_pass && !stencil)
    {
        return;
    }
    float diffuse[4] = {color[0], color[1], color[2], color[3]};
    float current[4] = {color[0], color[1], color[2], color[3]};
    float specular[4] = {spec[0], spec[1], spec[2], spec[3]};
    float factor[4], temp[4] = {0, 0, 0, 0};
    unpack(rs[60], factor);
    for (unsigned stage = 0; stage < V3_MAX_STAGES; ++stage)
    {
        const uint32_t *ts = st->stage[stage];
        if (ts[1] == 1) /* COLOROP disable ends the cascade */
        {
            break;
        }
        float texture[4] = {1, 1, 1, 1};
        const V3Texture *t = st->texture[stage];
        if (t)
        {
            const unsigned set = ts[11] & 0xffff;
            const unsigned k = set < 2 && set < (texture_sets ? texture_sets : 1) ? set : 0;
            sample(t, st->sampler[stage], u[k], v[k], texture);
        }
        static const float zero[4] = {0, 0, 0, 0};
        float m1[4], m2[4], m0[4], result[4];
        const float *a1 = argument(ts[2], diffuse, current, texture, factor, specular, temp, m1);
        const float *a2 = argument(ts[3], diffuse, current, texture, factor, specular, temp, m2);
        const float *a0 = zero;
        if (ts[1] == 25 || ts[1] == 26) /* only MULTIPLYADD and LERP read the third */
        {
            a0 = argument(ts[26], diffuse, current, texture, factor, specular, temp, m0);
        }
        for (unsigned k = 0; k < 3; ++k)
        {
            result[k] = clampf(op(ts[1], k, a1, a2, a0, diffuse, texture, factor, current));
        }
        if (ts[1] == 24)
        {
            result[3] = result[0];
        }
        float n1[4], n2[4], n0[4];
        const float *b1 = argument(ts[5], diffuse, current, texture, factor, specular, temp, n1);
        const float *b2 = argument(ts[6], diffuse, current, texture, factor, specular, temp, n2);
        const float *b0 = zero;
        if (ts[4] == 25 || ts[4] == 26)
        {
            b0 = argument(ts[27], diffuse, current, texture, factor, specular, temp, n0);
        }
        if (ts[4] != 1)
        {
            result[3] = clampf(op(ts[4], 3, b1, b2, b0, diffuse, texture, factor, current));
        }
        else
        {
            result[3] = current[3];
        }
        float *destination = ts[28] == 5 ? temp : current;
        for (unsigned k = 0; k < 4; ++k)
        {
            destination[k] = result[k];
        }
    }
    if (rs[29]) /* SPECULARENABLE */
    {
        for (unsigned k = 0; k < 3; ++k)
        {
            current[k] = clampf(current[k] + specular[k]);
        }
    }
    if (rs[15]) /* alpha test */
    {
        const float a = (float)(uint32_t)(clampf(current[3]) * 255.0f + 0.5f);
        if (!compare(rs[25], a, (float)(rs[24] & 255)))
        {
            return;
        }
    }
    /* Direct3D's order: alpha test, stencil test, depth test; the stencil operation is the one
     * for the first test that failed, written through the write mask. */
    if (stencil)
    {
        const uint32_t ref = rs[57] & 255, mask = rs[58], value = s->stencil[at];
        const int stencil_pass = compare(rs[56], (float)(ref & mask), (float)(value & mask));
        const uint32_t operation = !stencil_pass ? rs[53] : !depth_pass ? rs[54] : rs[55];
        const uint32_t write = rs[59] & 255;
        s->stencil[at] = (uint8_t)((value & ~write) | (stencil_op(operation, value, ref) & write));
        if (!stencil_pass || !depth_pass)
        {
            return;
        }
    }
    float out[4];
    if (rs[27]) /* alpha blending */
    {
        float dst[4], fs[4], fd[4];
        unpack(s->color[at], dst);
        uint32_t src_blend = rs[19], dst_blend = rs[20];
        if (src_blend == 12) /* BOTHSRCALPHA */
        {
            src_blend = 5;
            dst_blend = 6;
        }
        else if (src_blend == 13)
        {
            src_blend = 6;
            dst_blend = 5;
        }
        blend_factor(src_blend, current, dst, fs);
        blend_factor(dst_blend, current, dst, fd);
        for (unsigned k = 0; k < 4; ++k)
        {
            const float a = current[k] * fs[k], b = dst[k] * fd[k];
            switch (rs[171])
            {
                case 2:
                    out[k] = a - b;
                    break;
                case 3:
                    out[k] = b - a;
                    break;
                case 4:
                    out[k] = current[k] < dst[k] ? current[k] : dst[k];
                    break;
                case 5:
                    out[k] = current[k] > dst[k] ? current[k] : dst[k];
                    break;
                default:
                    out[k] = a + b;
                    break;
            }
        }
    }
    else
    {
        for (unsigned k = 0; k < 4; ++k)
        {
            out[k] = current[k];
        }
    }
    const uint32_t mask = rs[168];
    uint32_t pixel = pack(out);
    if ((mask & 15) != 15)
    {
        uint32_t keep = 0;
        if (!(mask & 1))
            keep |= 0x00ff0000u;
        if (!(mask & 2))
            keep |= 0x0000ff00u;
        if (!(mask & 4))
            keep |= 0x000000ffu;
        if (!(mask & 8))
            keep |= 0xff000000u;
        pixel = (pixel & ~keep) | (s->color[at] & keep);
    }
    s->color[at] = pixel;
    if (rs[7] && rs[14])
    {
        s->depth[at] = z;
    }
}

/* --- triangles ----------------------------------------------------------------------------------
 */

static int top_left(float ax, float ay, float bx, float by)
{
    /* Clockwise screen-space triangles (y down): a top edge is horizontal going right, a left
     * edge goes up. */
    return (ay == by && bx > ax) || by < ay;
}

/* Clips the triangle to the screen and adds it to the draw's list. */
static void triangle(Soft *s, const V3RenderState *st, const Out *a, const Out *b, const Out *c,
                     const Out *flat)
{
    float area = edge(a->x, a->y, b->x, b->y, c->x, c->y);
    if (area == 0.0f)
    {
        return;
    }
    if (area < 0.0f)
    {
        const Out *t = b;
        b = c;
        c = t;
        area = -area;
    }
    int32_t minx = (int32_t)ceilf(fminf(a->x, fminf(b->x, c->x)));
    int32_t maxx = (int32_t)floorf(fmaxf(a->x, fmaxf(b->x, c->x)));
    int32_t miny = (int32_t)ceilf(fminf(a->y, fminf(b->y, c->y)));
    int32_t maxy = (int32_t)floorf(fmaxf(a->y, fmaxf(b->y, c->y)));
    int32_t clip_x0 = (int32_t)st->viewport.x, clip_y0 = (int32_t)st->viewport.y;
    int32_t clip_x1 = (int32_t)(st->viewport.x + st->viewport.width) - 1;
    int32_t clip_y1 = (int32_t)(st->viewport.y + st->viewport.height) - 1;
    if (st->render[174]) /* scissor */
    {
        if (st->scissor.left > clip_x0)
            clip_x0 = st->scissor.left;
        if (st->scissor.top > clip_y0)
            clip_y0 = st->scissor.top;
        if (st->scissor.right - 1 < clip_x1)
            clip_x1 = st->scissor.right - 1;
        if (st->scissor.bottom - 1 < clip_y1)
            clip_y1 = st->scissor.bottom - 1;
    }
    if (clip_x1 >= (int32_t)s->width)
        clip_x1 = (int32_t)s->width - 1;
    if (clip_y1 >= (int32_t)s->height)
        clip_y1 = (int32_t)s->height - 1;
    if (minx < clip_x0)
        minx = clip_x0;
    if (miny < clip_y0)
        miny = clip_y0;
    if (maxx > clip_x1)
        maxx = clip_x1;
    if (maxy > clip_y1)
        maxy = clip_y1;
    if (minx > maxx || miny > maxy)
    {
        return;
    }
    if (s->triangle_count == s->triangle_capacity)
    {
        const uint32_t capacity = s->triangle_capacity * 2 + 64;
        Triangle *grown = realloc(s->triangles, capacity * sizeof *grown);
        if (!grown)
        {
            v3_fatal("out of memory for %u triangles", (unsigned)capacity);
        }
        s->triangles = grown;
        s->triangle_capacity = capacity;
    }
    Triangle *t = &s->triangles[s->triangle_count++];
    t->a = *a;
    t->b = *b;
    t->c = *c;
    t->flat = flat;
    t->minx = minx;
    t->maxx = maxx;
    t->miny = miny;
    t->maxy = maxy;
    t->inv_area = 1.0f / area;
    t->tl0 = top_left(b->x, b->y, c->x, c->y);
    t->tl1 = top_left(c->x, c->y, a->x, a->y);
    t->tl2 = top_left(a->x, a->y, b->x, b->y);
    s->pixels += (uint64_t)(maxx - minx + 1) * (uint64_t)(maxy - miny + 1);
}

/* Whether any stage, or the specular add, reads the specular colour. */
static int uses_specular(const V3RenderState *st)
{
    static const uint8_t arguments[] = {2, 3, 5, 6, 26, 27};
    if (st->render[29])
    {
        return 1;
    }
    for (unsigned stage = 0; stage < V3_MAX_STAGES && st->stage[stage][1] != 1; ++stage)
    {
        for (unsigned i = 0; i < sizeof arguments; ++i)
        {
            if ((st->stage[stage][arguments[i]] & 7) == 4)
            {
                return 1;
            }
        }
    }
    return 0;
}

/* The rows of the triangle that fall to thread `band` of `bands`. */
static void rasterize(Soft *s, const V3RenderState *st, unsigned texture_sets, const Triangle *t,
                      unsigned band, unsigned bands)
{
    const Out *a = &t->a, *b = &t->b, *c = &t->c, *flat = t->flat;
    const float inv_area = t->inv_area;
    const int flat_shade = st->render[9] == 1;
    const int specular = uses_specular(st), second_set = texture_sets > 1;
    for (int32_t y = t->miny; y <= t->maxy; ++y)
    {
        if (bands > 1 && (unsigned)(y >> BAND_SHIFT) % bands != band)
        {
            continue;
        }
        const float py = (float)y;
        int inside = 0;
        for (int32_t x = t->minx; x <= t->maxx; ++x)
        {
            const float px = (float)x;
            const float w0 = edge(b->x, b->y, c->x, c->y, px, py);
            const float w1 = edge(c->x, c->y, a->x, a->y, px, py);
            const float w2 = edge(a->x, a->y, b->x, b->y, px, py);
            if (w0 < 0 || w1 < 0 || w2 < 0 || (w0 == 0 && !t->tl0) || (w1 == 0 && !t->tl1) ||
                (w2 == 0 && !t->tl2))
            {
                /* Each edge function is monotonic along a row, rounding included, so the covered
                 * pixels are one run. */
                if (inside)
                {
                    break;
                }
                continue;
            }
            inside = 1;
            const float l0 = w0 * inv_area, l1 = w1 * inv_area, l2 = w2 * inv_area;
            const float z = l0 * a->z + l1 * b->z + l2 * c->z;
            const float q0 = l0 * a->rhw, q1 = l1 * b->rhw, q2 = l2 * c->rhw;
            const float q = q0 + q1 + q2;
            const float iq = q != 0.0f ? 1.0f / q : 0.0f;
            float color[4], spec[4] = {0}, u[2] = {0}, v[2] = {0};
            for (unsigned k = 0; k < 4; ++k)
            {
                color[k] = flat_shade
                               ? flat->color[k]
                               : (q0 * a->color[k] + q1 * b->color[k] + q2 * c->color[k]) * iq;
            }
            for (unsigned k = 0; specular && k < 4; ++k)
            {
                spec[k] = flat_shade ? flat->spec[k]
                                     : (q0 * a->spec[k] + q1 * b->spec[k] + q2 * c->spec[k]) * iq;
            }
            for (unsigned k = 0; k < (second_set ? 2u : 1u); ++k)
            {
                u[k] = (q0 * a->u[k] + q1 * b->u[k] + q2 * c->u[k]) * iq;
                v[k] = (q0 * a->v[k] + q1 * b->v[k] + q2 * c->v[k]) * iq;
            }
            shade(s, st, texture_sets, (uint32_t)x, (uint32_t)y, z, color, spec, u, v);
        }
    }
}

/* --- threads ------------------------------------------------------------------------------------
 */

static struct
{
    pthread_mutex_t lock;
    pthread_cond_t start, done;
    unsigned threads; /* the drawing thread included; 0 before the first large draw */
    unsigned first_core;
    unsigned draw, busy;
    Soft *soft;
    const V3RenderState *state;
    unsigned texture_sets;
} pool = {PTHREAD_MUTEX_INITIALIZER, PTHREAD_COND_INITIALIZER, PTHREAD_COND_INITIALIZER};

static void rasterize_band(Soft *s, const V3RenderState *st, unsigned texture_sets, unsigned band,
                           unsigned bands)
{
    for (uint32_t i = 0; i < s->triangle_count; ++i)
    {
        rasterize(s, st, texture_sets, &s->triangles[i], band, bands);
    }
}

/* The consoles keep a thread on the core that started it unless it is told otherwise. */
static void move_to_core(unsigned band)
{
#if defined(__SWITCH__)
    const unsigned core = (pool.first_core + band) % 3;
    svcSetThreadCoreMask(CUR_THREAD_HANDLE, (int)core, 1u << core);
#elif defined(__WIIU__)
    OSSetThreadAffinity(OSGetCurrentThread(), 1u << ((pool.first_core + band) % 3));
#else
    (void)band;
#endif
}

static void *worker(void *argument)
{
    const unsigned band = (unsigned)(uintptr_t)argument;
    move_to_core(band);
    unsigned seen = 0;
    pthread_mutex_lock(&pool.lock);
    for (;;)
    {
        while (pool.draw == seen)
        {
            pthread_cond_wait(&pool.start, &pool.lock);
        }
        seen = pool.draw;
        pthread_mutex_unlock(&pool.lock);
        rasterize_band(pool.soft, pool.state, pool.texture_sets, band, pool.threads);
        pthread_mutex_lock(&pool.lock);
        if (--pool.busy == 0)
        {
            pthread_cond_signal(&pool.done);
        }
    }
    return NULL;
}

/* One thread per core (V3_RASTER_THREADS=n overrides it, to compare). */
static unsigned processor_count(void)
{
    const char *e = getenv("V3_RASTER_THREADS");
    long n = 1;
    if (e)
    {
        n = atol(e);
    }
    else
    {
#if defined(__SWITCH__) || defined(__WIIU__)
        n = 3;
#elif defined(__3DS__)
        n = 1; /* the second core needs a time limit set and is shared with the system */
#elif defined(_WIN32)
        e = getenv("NUMBER_OF_PROCESSORS");
        n = e ? atol(e) : 1;
#else
        n = sysconf(_SC_NPROCESSORS_ONLN);
#endif
    }
    return n < 1 ? 1u : n > MAX_THREADS ? MAX_THREADS : (unsigned)n;
}

static void start_threads(void)
{
    const unsigned wanted = processor_count();
#if defined(__SWITCH__)
    pool.first_core = svcGetCurrentProcessorNumber();
#elif defined(__WIIU__)
    pool.first_core = OSGetCoreId();
#endif
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, 256u << 10);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    unsigned started = 1;
    pthread_t t;
    /* A worker reads pool.threads only after the first draw, which is after this. */
    while (started < wanted && pthread_create(&t, &attr, worker, (void *)(uintptr_t)started) == 0)
    {
        ++started;
    }
    pthread_attr_destroy(&attr);
    pool.threads = started;
}

static void rasterize_draw(Soft *s, const V3RenderState *st, unsigned texture_sets)
{
    stencil_on(st->render); /* reads its setting once, before the threads do */
    if (s->pixels >= V3_PARALLEL_PIXELS && !pool.threads)
    {
        start_threads();
    }
    if (s->pixels < V3_PARALLEL_PIXELS || pool.threads < 2)
    {
        rasterize_band(s, st, texture_sets, 0, 1);
        return;
    }
    pthread_mutex_lock(&pool.lock);
    pool.soft = s;
    pool.state = st;
    pool.texture_sets = texture_sets;
    pool.busy = pool.threads - 1;
    ++pool.draw;
    pthread_cond_broadcast(&pool.start);
    pthread_mutex_unlock(&pool.lock);
    rasterize_band(s, st, texture_sets, 0, pool.threads);
    pthread_mutex_lock(&pool.lock);
    while (pool.busy)
    {
        pthread_cond_wait(&pool.done, &pool.lock);
    }
    pthread_mutex_unlock(&pool.lock);
}

static void clipped_triangle(Soft *s, const V3RenderState *st, const V3Draw *d, const Out *a,
                             const Out *b, const Out *c)
{
    /* Cull on screen-space winding (clockwise is front). */
    if (d->pretransformed)
    {
        if (culled(st, edge(a->x, a->y, b->x, b->y, c->x, c->y)))
        {
            return;
        }
        triangle(s, st, a, b, c, a);
        return;
    }
    Out poly[4];
    const unsigned n = clip_near(st, a, b, c, poly);
    if (n == 0)
    {
        return;
    }
    const float area = edge(poly[0].x, poly[0].y, poly[1].x, poly[1].y, poly[2].x, poly[2].y);
    if (culled(st, area))
    {
        return;
    }
    for (unsigned i = 1; i + 1 < n; ++i)
    {
        triangle(s, st, &poly[0], &poly[i], &poly[i + 1], a);
    }
}

static void soft_draw(V3Renderer *r, const V3RenderState *st, const V3Draw *d)
{
    Soft *s = (Soft *)r;
    if (!s->color)
    {
        return;
    }
    if (d->vertex_count > s->out_capacity)
    {
        s->out_capacity = d->vertex_count + 256;
        s->out = realloc(s->out, s->out_capacity * sizeof(Out));
    }
    process(s->out, st, d);
    s->triangle_count = 0;
    s->pixels = 0;
    const uint32_t n = d->indices ? d->index_count : d->vertex_count;
#define V(i) (&s->out[d->indices ? d->indices[(i)] : (i)])
    switch (d->primitive)
    {
        case 4:
            for (uint32_t i = 0; i + 2 < n; i += 3)
            {
                clipped_triangle(s, st, d, V(i), V(i + 1), V(i + 2));
            }
            break;
        case 5:
            for (uint32_t i = 0; i + 2 < n; ++i)
            {
                if (i & 1)
                {
                    clipped_triangle(s, st, d, V(i + 1), V(i), V(i + 2));
                }
                else
                {
                    clipped_triangle(s, st, d, V(i), V(i + 1), V(i + 2));
                }
            }
            break;
        case 6:
            for (uint32_t i = 1; i + 1 < n; ++i)
            {
                clipped_triangle(s, st, d, V(0), V(i), V(i + 1));
            }
            break;
        default:
            /* Points and lines: not used by the game's renderer so far. */
            break;
    }
#undef V
    rasterize_draw(s, st, d->texture_sets);
}

static void soft_present(V3Renderer *r)
{
    Soft *s = (Soft *)r;
    if (v3_platform->present && s->color)
    {
        const V3Frame frame = {s->width, s->height, s->color};
        v3_platform->present(&frame);
    }
}

static void soft_read_back(V3Renderer *r, uint32_t *out, uint32_t width, uint32_t height)
{
    Soft *s = (Soft *)r;
    for (uint32_t y = 0; y < height; ++y)
    {
        for (uint32_t x = 0; x < width; ++x)
        {
            out[y * width + x] = x < s->width && y < s->height ? s->color[y * s->width + x] : 0;
        }
    }
}

V3Renderer *v3_renderer(void)
{
    static Soft soft = {
        .base = {soft_begin, soft_clear, soft_draw, NULL, NULL, soft_present, soft_read_back}};
    return &soft.base;
}
