/* A recompiled game on the Wii (Vertrix 3, Vertrix 2 v1.2 and v2.0): the game reads its archive
 * and keeps its settings in sd:/apps/FOLDER/ (v3_wii_folder: vertrix3, vertrix2, vertrix2-v12) or
 * in the folder the launcher passes (launcher/app.h), draws through GX (render_gx.c) or hands over
 * the frames it drew itself (DirectDraw), plays the wave-out stream on an ASND voice, and gets its
 * keyboard and mouse from the controllers:
 *
 *   D-pad, Nunchuk/Classic stick   arrow keys (player 1: left, right, Up permutes, down)
 *   B                              Up (permute)
 *   A                              mouse click where the remote points (menus)
 *   1, 2                           Enter, Space
 *   Plus, Minus                    Escape
 *   Home                           back to the launcher or the loader
 *
 * A USB keyboard and mouse work as themselves. The log goes to FOLDER.log in that folder. */
#include <asndlib.h>
#include <fat.h>
#include <gccore.h>
#include <malloc.h>
#include <ogc/lwp_watchdog.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <wiiuse/wpad.h>

#include "app.h"
#include "input_wii.h"
#include "process.h"
#include "render.h"
#include "runtime.h"
#include "wii_audio.h"

#include "v3_image_bin.h"

#define WIDTH 640
#define HEIGHT 480

/* sd:/apps/FOLDER, where the game's files are. */
static char directory[160];

/* --- log ---------------------------------------------------------------------------------- */

static FILE *log_file;
static mutex_t log_lock = LWP_MUTEX_NULL;

uint64_t v3_microseconds(void)
{
    static uint64_t started;
    const uint64_t now = ticks_to_microsecs(gettime());
    if (!started)
    {
        started = now;
    }
    return now - started + 1000000u;
}

void v3_sleep_ms(uint32_t ms)
{
    usleep(ms * 1000u);
}

void v3_log(const char *format, ...)
{
    if (log_lock != LWP_MUTEX_NULL)
    {
        LWP_MutexLock(log_lock);
    }
    va_list args;
    va_start(args, format);
    char line[512];
    int n = snprintf(line, sizeof line, "[%7.3f] ", (double)(v3_microseconds() - 1000000u) / 1e6);
    vsnprintf(line + n, sizeof line - (size_t)n, format, args);
    va_end(args);
    if (log_file)
    {
        fputs(line, log_file);
        fputc('\n', log_file);
        fflush(log_file);
        /* libfat writes to the card only on a sync or a close: without it a crash leaves the log
         * from before the crash unwritten. */
        fsync(fileno(log_file));
    }
    printf("%s\n", line); /* Dolphin's log shows OSReport/stdout */
    if (log_lock != LWP_MUTEX_NULL)
    {
        LWP_MutexUnlock(log_lock);
    }
}

_Noreturn void v3_fatal(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    char line[512];
    vsnprintf(line, sizeof line, format, args);
    va_end(args);
    v3_log("FATAL: %s", line);
    if (log_file)
    {
        fclose(log_file);
    }
    exit(2);
}

/* --- video -------------------------------------------------------------------------------- */

static GXRModeObj *mode;
static void *xfb[2];
static unsigned xfb_next;
static volatile u32 retraces;
static u32 queued_at; /* `retraces` when the last picture was queued */

static void retraced(u32 count)
{
    (void)count;
    ++retraces;
}
static unsigned frames;

static void video_init(void)
{
    VIDEO_Init();
    mode = VIDEO_GetPreferredMode(NULL);
    for (int i = 0; i < 2; ++i)
    {
        xfb[i] = MEM_K0_TO_K1(SYS_AllocateFramebuffer(mode));
        VIDEO_ClearFrameBuffer(mode, xfb[i], COLOR_BLACK);
    }
    VIDEO_Configure(mode);
    VIDEO_SetPostRetraceCallback(retraced);
    VIDEO_SetNextFramebuffer(xfb[0]);
    VIDEO_SetBlack(FALSE);
    VIDEO_Flush();
    VIDEO_WaitVSync();
    if (mode->viTVMode & VI_NON_INTERLACE)
    {
        VIDEO_WaitVSync();
    }
    void *fifo = memalign(32, 512 * 1024);
    memset(fifo, 0, 512 * 1024);
    GX_Init(fifo, 512 * 1024);
    GXColor black = {0, 0, 0, 255};
    GX_SetCopyClear(black, 0x00ffffff);
    /* The game draws 640x480 into the EFB; the display copy scales it to the TV's lines. */
    GX_SetDispCopySrc(0, 0, WIDTH, HEIGHT);
    const f32 scale = GX_GetYScaleFactor(HEIGHT, mode->xfbHeight);
    const u32 lines = GX_SetDispCopyYScale(scale);
    GX_SetDispCopyDst(mode->fbWidth, (u16)lines);
    GX_SetCopyFilter(mode->aa, mode->sample_pattern, GX_TRUE, mode->vfilter);
    GX_SetFieldMode(mode->field_rendering,
                    mode->viHeight == 2 * mode->xfbHeight ? GX_ENABLE : GX_DISABLE);
    GX_SetPixelFmt(GX_PF_RGB8_Z24, GX_ZC_LINEAR);
    GX_SetDispCopyGamma(GX_GM_1_0);
    GX_SetViewport(0, 0, WIDTH, HEIGHT, 0, 1);
    GX_SetScissor(0, 0, WIDTH, HEIGHT);
}

#ifdef V3_WII_SHOTS
/* Debug builds: every V3_WII_SHOTS-th frame as sd:/apps/FOLDER/shots/frameNNNNN.ppm. */
static void shot(const V3Frame *frame)
{
    static uint32_t *pixels;
    char path[128];
    if (!pixels)
    {
        pixels = malloc(WIDTH * HEIGHT * 4);
        snprintf(path, sizeof path, "%s/shots", directory);
        mkdir(path, 0777);
    }
    if (frame->pixels && frame->width == WIDTH && frame->height == HEIGHT)
    {
        memcpy(pixels, frame->pixels, WIDTH * HEIGHT * 4);
    }
    else if (frame->bgrx && frame->width == WIDTH && frame->height == HEIGHT)
    {
        for (int y = 0; y < HEIGHT; ++y)
        {
            const uint32_t *in = (const uint32_t *)(frame->bgrx + y * frame->pitch);
            for (int x = 0; x < WIDTH; ++x)
            {
                pixels[y * WIDTH + x] = __builtin_bswap32(in[x]);
            }
        }
    }
    else
    {
        v3_renderer()->read_back(v3_renderer(), pixels, WIDTH, HEIGHT);
    }
    snprintf(path, sizeof path, "%s/shots/frame%05u.ppm", directory, frames);
    FILE *f = fopen(path, "wb");
    if (!f)
    {
        return;
    }
    fprintf(f, "P6\n%d %d\n255\n", WIDTH, HEIGHT);
    static uint8_t row[WIDTH * 3];
    for (int y = 0; y < HEIGHT; ++y)
    {
        for (int x = 0; x < WIDTH; ++x)
        {
            const uint32_t c = pixels[y * WIDTH + x];
            row[3 * x] = (uint8_t)(c >> 16);
            row[3 * x + 1] = (uint8_t)(c >> 8);
            row[3 * x + 2] = (uint8_t)c;
        }
        fwrite(row, 1, sizeof row, f);
    }
    fclose(f);
}
#endif

/* The game's own 32-bit surface is not rearranged on the CPU. Its bytes (blue, green, red,
 * unused) are read by GX as two IA8 texels a pixel, and two TEV stages put the channels back
 * together. That leaves only the move into 4x4 texel tiles (two pixels by four rows, 8 bytes a
 * row), made with 64-bit FPU loads that keep every bit. Each 32-byte tile is zeroed in the cache
 * before it is filled, so that it is never first read from memory. A texture is at most 1024
 * texels wide, so a frame is two textures side by side. */
static void tile_words(uint8_t *out, const uint8_t *pixels, uint32_t pitch, uint32_t w, uint32_t h)
{
    const uint32_t two = 2 * pitch, three = 3 * pitch;
    for (uint32_t ty = 0; ty < h; ty += 4)
    {
        const uint8_t *row = pixels + ty * pitch;
        for (uint32_t tx = 0; tx < w; tx += 2, row += 8, out += 32)
        {
            if ((tx & 6u) == 0) /* a new line of each of the four rows soon */
            {
                __builtin_prefetch(row + 64);
                __builtin_prefetch(row + pitch + 64);
                __builtin_prefetch(row + two + 64);
                __builtin_prefetch(row + three + 64);
            }
            __asm__ volatile("dcbz 0,%0\n\t"
                             "lfd 0,0(%1)\n\t"
                             "lfdx 1,%1,%2\n\t"
                             "lfdx 2,%1,%3\n\t"
                             "lfdx 3,%1,%4\n\t"
                             "stfd 0,0(%0)\n\t"
                             "stfd 1,8(%0)\n\t"
                             "stfd 2,16(%0)\n\t"
                             "stfd 3,24(%0)"
                             :
                             : "b"(out), "b"(row), "r"(pitch), "r"(two), "r"(three)
                             : "fr0", "fr1", "fr2", "fr3", "memory");
        }
    }
}

/* The two stages that read such a texture: green and blue from a pixel's first texel, then red
 * from its second added to them. */
static void combine_words(void)
{
    GX_SetNumTexGens(2);
    GX_SetTexCoordGen(GX_TEXCOORD1, GX_TG_MTX2x4, GX_TG_TEX1, GX_IDENTITY);
    GX_SetNumTevStages(2);
    GX_SetTevSwapModeTable(GX_TEV_SWAP1, GX_CH_RED, GX_CH_GREEN, GX_CH_ALPHA, GX_CH_ALPHA);
    GX_SetTevSwapModeTable(GX_TEV_SWAP2, GX_CH_ALPHA, GX_CH_ALPHA, GX_CH_ALPHA, GX_CH_ALPHA);
    GX_SetTevKColor(GX_KCOLOR0, (GXColor){0, 255, 255, 0});
    GX_SetTevKColor(GX_KCOLOR1, (GXColor){255, 0, 0, 0});
    for (u8 stage = GX_TEVSTAGE0; stage <= GX_TEVSTAGE1; ++stage)
    {
        const u8 first = stage == GX_TEVSTAGE0;
        GX_SetTevDirect(stage);
        GX_SetTevOrder(stage, first ? GX_TEXCOORD0 : GX_TEXCOORD1, GX_TEXMAP0, GX_COLORNULL);
        GX_SetTevSwapMode(stage, GX_TEV_SWAP0, first ? GX_TEV_SWAP1 : GX_TEV_SWAP2);
        GX_SetTevKColorSel(stage, first ? GX_TEV_KCSEL_K0 : GX_TEV_KCSEL_K1);
        GX_SetTevColorIn(stage, GX_CC_ZERO, GX_CC_TEXC, GX_CC_KONST,
                         first ? GX_CC_ZERO : GX_CC_CPREV);
        GX_SetTevColorOp(stage, GX_TEV_ADD, GX_TB_ZERO, GX_CS_SCALE_1, GX_TRUE, GX_TEVPREV);
        GX_SetTevAlphaIn(stage, GX_CA_ZERO, GX_CA_ZERO, GX_CA_ZERO, GX_CA_ZERO);
        GX_SetTevAlphaOp(stage, GX_TEV_ADD, GX_TB_ZERO, GX_CS_SCALE_1, GX_TRUE, GX_TEVPREV);
    }
}

/* A frame the game drew itself (DirectDraw), drawn over the EFB from textures in 4x4 tiles. A
 * 32-bit surface is read as above; other depths arrive as 0xAARRGGBB rows and become one RGBA8
 * texture (each tile's alpha and red pairs, then its green and blue pairs). */
static void draw_frame(const V3Frame *frame)
{
    static uint8_t *tiles;
    static uint32_t tiles_size;
    static GXTexObj texture[2];
    const uint32_t w = frame->width & ~3u, h = frame->height & ~3u;
    if (w == 0 || h == 0)
    {
        return;
    }
    if (w * h * 4 > tiles_size)
    {
        free(tiles);
        tiles_size = w * h * 4;
        tiles = memalign(32, tiles_size);
        if (!tiles)
        {
            tiles_size = 0;
            v3_log("no memory for the frame texture");
            return;
        }
    }
    GX_DrawDone(); /* the last frame's draw has read the texture */
    const int words = frame->bgrx != NULL;
    const unsigned parts = words ? 2 : 1;
    const uint32_t part = w / parts; /* pixels across one texture */
    if (words)
    {
        for (unsigned i = 0; i < 2; ++i)
        {
            tile_words(tiles + i * part * h * 4, frame->bgrx + i * part * 4, frame->pitch, part, h);
        }
    }
    uint8_t *out = tiles;
    for (uint32_t ty = 0; frame->pixels && ty < h; ty += 4)
    {
        for (uint32_t tx = 0; tx < w; tx += 4)
        {
            for (uint32_t y = 0; y < 4; ++y)
            {
                const uint32_t *in = frame->pixels + (ty + y) * frame->width + tx;
                for (uint32_t x = 0; x < 4; ++x)
                {
                    const uint32_t c = in[x];
                    out[8 * y + 2 * x] = (uint8_t)(c >> 24);
                    out[8 * y + 2 * x + 1] = (uint8_t)(c >> 16);
                    out[32 + 8 * y + 2 * x] = (uint8_t)(c >> 8);
                    out[32 + 8 * y + 2 * x + 1] = (uint8_t)c;
                }
            }
            out += 64;
        }
    }
    DCFlushRange(tiles, w * h * 4);
    GX_InvalidateTexAll();
    const uint32_t texels = words ? 2 * part : part;
    for (unsigned i = 0; i < parts; ++i)
    {
        GX_InitTexObj(&texture[i], tiles + i * part * h * 4, (u16)texels, (u16)h,
                      words ? GX_TF_IA8 : GX_TF_RGBA8, GX_CLAMP, GX_CLAMP, GX_FALSE);
        GX_InitTexObjFilterMode(&texture[i], GX_NEAR, GX_NEAR);
    }

    Mtx44 projection;
    guOrtho(projection, 0, HEIGHT, 0, WIDTH, 0, 1);
    GX_LoadProjectionMtx(projection, GX_ORTHOGRAPHIC);
    Mtx identity;
    guMtxIdentity(identity);
    GX_LoadPosMtxImm(identity, GX_PNMTX0);
    GX_SetCurrentMtx(GX_PNMTX0);
    GX_SetViewport(0, 0, WIDTH, HEIGHT, 0, 1);
    GX_SetScissor(0, 0, WIDTH, HEIGHT);
    GX_ClearVtxDesc();
    GX_SetVtxDesc(GX_VA_POS, GX_DIRECT);
    GX_SetVtxDesc(GX_VA_TEX0, GX_DIRECT);
    GX_SetVtxAttrFmt(GX_VTXFMT1, GX_VA_POS, GX_POS_XY, GX_F32, 0);
    GX_SetVtxAttrFmt(GX_VTXFMT1, GX_VA_TEX0, GX_TEX_ST, GX_F32, 0);
    if (words)
    {
        GX_SetVtxDesc(GX_VA_TEX1, GX_DIRECT);
        GX_SetVtxAttrFmt(GX_VTXFMT1, GX_VA_TEX1, GX_TEX_ST, GX_F32, 0);
    }
    GX_SetNumChans(0);
    GX_SetNumIndStages(0);
    GX_SetTexCoordGen(GX_TEXCOORD0, GX_TG_MTX2x4, GX_TG_TEX0, GX_IDENTITY);
    if (words)
    {
        combine_words();
    }
    else
    {
        GX_SetNumTexGens(1);
        GX_SetNumTevStages(1);
        GX_SetTevDirect(GX_TEVSTAGE0);
        GX_SetTevOrder(GX_TEVSTAGE0, GX_TEXCOORD0, GX_TEXMAP0, GX_COLORNULL);
        GX_SetTevSwapMode(GX_TEVSTAGE0, GX_TEV_SWAP0, GX_TEV_SWAP0);
        GX_SetTevOp(GX_TEVSTAGE0, GX_REPLACE);
    }
    GX_SetZMode(GX_FALSE, GX_ALWAYS, GX_FALSE);
    GX_SetBlendMode(GX_BM_NONE, GX_BL_ONE, GX_BL_ZERO, GX_LO_CLEAR);
    GX_SetAlphaCompare(GX_ALWAYS, 0, GX_AOP_AND, GX_ALWAYS, 0);
    GX_SetCullMode(GX_CULL_NONE);
    GX_SetColorUpdate(GX_TRUE);
    /* A pixel's centre has to fall on the centre of its first texel, and of its second. */
    const f32 quarter = words ? 0.5f / (f32)texels : 0.0f;
    const f32 next = words ? 1.0f / (f32)texels : 0.0f;
    for (unsigned i = 0; i < parts; ++i)
    {
        GX_LoadTexObj(&texture[i], GX_TEXMAP0);
        const f32 left = (f32)(i * part), right = (f32)((i + 1) * part);
        const f32 corners[4][4] = {
            {left, 0, 0, 0}, {right, 0, 1, 0}, {right, (f32)h, 1, 1}, {left, (f32)h, 0, 1}};
        GX_Begin(GX_QUADS, GX_VTXFMT1, 4);
        for (unsigned k = 0; k < 4; ++k)
        {
            const f32 s = corners[k][2] - quarter;
            GX_Position2f32(corners[k][0], corners[k][1]);
            GX_TexCoord2f32(s, corners[k][3]);
            if (words)
            {
                GX_TexCoord2f32(s + next, corners[k][3]);
            }
        }
        GX_End();
    }
}

#ifdef V3_PROF
/* A millisecond alarm counts where the processor was, in 64-byte steps of the program. The
 * report names the busiest steps; nm on the ELF names them. */
#define SAMPLE_BASE 0x80004000u
#define SAMPLE_STEP 64u
#define SAMPLE_COUNT (12u * 1024u * 1024u / SAMPLE_STEP)
static uint16_t samples[SAMPLE_COUNT];
static uint32_t sampled, sampled_outside;
static volatile uint32_t interrupted_pc;

/* The alarm runs from the decrementer exception, and libogc2 does not pass it the interrupted
 * context. The link wraps the handler (vertrix3/Makefile) to keep the context's SRR0, its
 * second word. */
void __real_c_decrementer_handler(uint32_t *context);
void __wrap_c_decrementer_handler(uint32_t *context)
{
    interrupted_pc = context[1];
    __real_c_decrementer_handler(context);
}

static void sample(syswd_t alarm, void *argument)
{
    (void)alarm;
    (void)argument;
    const uint32_t pc = interrupted_pc;
    const uint32_t at = (pc - SAMPLE_BASE) / SAMPLE_STEP;
    ++sampled;
    if (at < SAMPLE_COUNT && samples[at] != 0xffffu)
    {
        ++samples[at];
    }
    else
    {
        ++sampled_outside;
    }
}

static void sample_start(void)
{
    static syswd_t alarm;
    const struct timespec period = {0, 1000000};
    SYS_CreateAlarm(&alarm);
    SYS_SetPeriodicAlarm(alarm, &period, &period, sample, NULL);
}

static void sample_report(void)
{
    v3_log("sample: %u taken, %u outside the program", (unsigned)sampled,
           (unsigned)sampled_outside);
    for (int i = 0; i < 40; ++i)
    {
        uint32_t best = 0;
        for (uint32_t at = 1; at < SAMPLE_COUNT; ++at)
        {
            best = samples[at] > samples[best] ? at : best;
        }
        if (!samples[best])
        {
            break;
        }
        v3_log("sample: %08x %u", (unsigned)(SAMPLE_BASE + best * SAMPLE_STEP), samples[best]);
        samples[best] = 0;
    }
    memset(samples, 0, sizeof samples);
    sampled = sampled_outside = 0;
}

/* Every ten seconds: frames shown, and where the time between them went. "game" is what is left
 * over: the recompiled code, the other host functions and any sleeping. */
static void profile(uint64_t draw, uint64_t wait)
{
    static uint64_t since, draws, waits;
    static unsigned count;
    const uint64_t now = v3_microseconds();
    draws += draw;
    waits += wait;
    ++count;
    if (!since)
    {
        since = now;
        sample_start();
        return;
    }
    if (now - since < 10000000u)
    {
        return;
    }
    const uint64_t all = now - since, host = v3_profile.blit + v3_profile.convert + draws + waits;
    v3_log("prof: %u frames in %u ms (%u.%u fps); ms: blit %u, convert %u, draw %u, vsync %u, "
           "game %u; blits %u (%u keyed, %u scaled, %u Kpixels)",
           count, (unsigned)(all / 1000u), (unsigned)(count * 1000000ull / all),
           (unsigned)(count * 10000000ull / all % 10u), (unsigned)(v3_profile.blit / 1000u),
           (unsigned)(v3_profile.convert / 1000u), (unsigned)(draws / 1000u),
           (unsigned)(waits / 1000u), (unsigned)((all > host ? all - host : 0) / 1000u),
           (unsigned)v3_profile.blits, (unsigned)v3_profile.keyed, (unsigned)v3_profile.scaled,
           (unsigned)(v3_profile.pixels / 1000u));
    memset(&v3_profile, 0, sizeof v3_profile);
    sample_report();
    since = v3_microseconds();
    draws = waits = 0;
    count = 0;
}
#endif

static void present(const V3Frame *frame)
{
#ifdef V3_PROF
    const uint64_t began = v3_microseconds();
#endif
    if (frame->pixels || frame->bgrx)
    {
        draw_frame(frame);
    }
#ifdef V3_WII_SHOTS
    if (frames % V3_WII_SHOTS == 0)
    {
        shot(frame);
    }
#endif
    GX_DrawDone();
#ifdef V3_PROF
    const uint64_t drawn = v3_microseconds();
#endif
    /* One picture a retrace, and the other buffer is free only once the last picture queued is
     * the one on screen. Waiting here, not after queueing, leaves the game to work meanwhile: a
     * frame that takes a little over a retrace no longer has to take two. */
    while (frames && retraces == queued_at)
    {
        VIDEO_WaitVSync();
    }
#ifdef V3_PROF
    const uint64_t waited = v3_microseconds() - drawn;
#endif
    GX_SetZMode(GX_TRUE, GX_LEQUAL, GX_TRUE);
    GX_SetColorUpdate(GX_TRUE);
    GX_CopyDisp(xfb[xfb_next], GX_TRUE);
    GX_DrawDone(); /* the copy is in memory before the picture is shown */
    VIDEO_SetNextFramebuffer(xfb[xfb_next]);
    VIDEO_Flush();
    queued_at = retraces;
#ifdef V3_PROF
    profile(v3_microseconds() - began - waited, waited);
#endif
    xfb_next ^= 1;
    if (++frames % 600 == 0)
    {
        const struct mallinfo m = mallinfo();
        v3_log("host memory: %u KB in use, %u KB free in the heap, MEM1 %u KB and MEM2 %u KB left",
               (unsigned)(m.uordblks >> 10), (unsigned)(m.fordblks >> 10),
               (unsigned)(SYS_GetArena1Size() >> 10), (unsigned)(SYS_GetArena2Size() >> 10));
    }
}

/* --- sound -------------------------------------------------------------------------------- */

static uint64_t wave_written, wave_rate_bytes, wave_start;
static uint32_t wave_rate, wave_channels, wave_bits;

static void wave_open(uint32_t rate, uint32_t channels, uint32_t bits)
{
    wave_rate = rate;
    wave_channels = channels;
    wave_bits = bits;
    wave_rate_bytes = (uint64_t)rate * channels * bits / 8u;
    wave_start = v3_microseconds();
    wave_written = 0;
}

static void wave_write(const uint8_t *samples, uint32_t bytes)
{
    vertrix_wii_stream_write(0, samples, bytes, wave_rate, wave_channels, wave_bits);
    wave_written += bytes;
}

/* The device plays in real time: what it has played is what the elapsed time covers. */
static uint64_t wave_played(void)
{
    const uint64_t elapsed = (v3_microseconds() - wave_start) * wave_rate_bytes / 1000000u;
    return elapsed < wave_written ? elapsed : wave_written;
}

/* --- input -------------------------------------------------------------------------------- */

static const struct
{
    uint32_t button;
    unsigned scan_code;
} pad_keys[] = {{WPAD_BUTTON_UP, 0xc8},    {WPAD_BUTTON_DOWN, 0xd0}, {WPAD_BUTTON_LEFT, 0xcb},
                {WPAD_BUTTON_RIGHT, 0xcd}, {WPAD_BUTTON_B, 0xc8},    {WPAD_BUTTON_1, 0x1c},
                {WPAD_BUTTON_2, 0x39},     {WPAD_BUTTON_PLUS, 0x01}, {WPAD_BUTTON_MINUS, 0x01}};

/* A USB keyboard: USB HID usage codes to DirectInput scan codes. */
static const uint8_t usb_scan_codes[0xe8] = {
    [0x04] = 0x1e, [0x05] = 0x30, [0x06] = 0x2e, [0x07] = 0x20, [0x08] = 0x12, [0x09] = 0x21,
    [0x0a] = 0x22, [0x0b] = 0x23, [0x0c] = 0x17, [0x0d] = 0x24, [0x0e] = 0x25, [0x0f] = 0x26,
    [0x10] = 0x32, [0x11] = 0x31, [0x12] = 0x18, [0x13] = 0x19, [0x14] = 0x10, [0x15] = 0x13,
    [0x16] = 0x1f, [0x17] = 0x14, [0x18] = 0x16, [0x19] = 0x2f, [0x1a] = 0x11, [0x1b] = 0x2d,
    [0x1c] = 0x15, [0x1d] = 0x2c, [0x1e] = 0x02, [0x1f] = 0x03, [0x20] = 0x04, [0x21] = 0x05,
    [0x22] = 0x06, [0x23] = 0x07, [0x24] = 0x08, [0x25] = 0x09, [0x26] = 0x0a, [0x27] = 0x0b,
    [0x28] = 0x1c, [0x29] = 0x01, [0x2a] = 0x0e, [0x2b] = 0x0f, [0x2c] = 0x39, [0x2d] = 0x0c,
    [0x2e] = 0x0d, [0x2f] = 0x1a, [0x30] = 0x1b, [0x31] = 0x2b, [0x33] = 0x27, [0x34] = 0x28,
    [0x35] = 0x29, [0x36] = 0x33, [0x37] = 0x34, [0x38] = 0x35, [0x39] = 0x3a, [0x3a] = 0x3b,
    [0x3b] = 0x3c, [0x3c] = 0x3d, [0x3d] = 0x3e, [0x3e] = 0x3f, [0x3f] = 0x40, [0x40] = 0x41,
    [0x41] = 0x42, [0x42] = 0x43, [0x43] = 0x44, [0x44] = 0x57, [0x45] = 0x58, [0x48] = 0xc5,
    [0x49] = 0xd2, [0x4a] = 0xc7, [0x4b] = 0xc9, [0x4c] = 0xd3, [0x4d] = 0xcf, [0x4e] = 0xd1,
    [0x4f] = 0xcd, [0x50] = 0xcb, [0x51] = 0xd0, [0x52] = 0xc8, [0x58] = 0x9c, [0xe0] = 0x1d,
    [0xe1] = 0x2a, [0xe2] = 0x38, [0xe4] = 0x9d, [0xe5] = 0x36, [0xe6] = 0xb8};

/* The game moves its own cursor from DirectInput's relative motion, two pixels per unit,
 * clamped to the screen, starting at the centre. The pointer is absolute, so the driver tracks
 * where the cursor must be and sends the difference; before a click it first pins the cursor to
 * the corner (one poll), then moves it exactly (the next poll), then presses (the one after),
 * as the game adds up the motion of one poll before clamping. */
static int cursor_x = WIDTH / 2, cursor_y = HEIGHT / 2;
static int target_x = WIDTH / 2, target_y = HEIGHT / 2;
static int click_phase; /* 0 idle, 1 pinned, 2 moved; then the press */
static int click_button;

static void cursor_to(int x, int y)
{
    const int dx = (x - cursor_x) / 2, dy = (y - cursor_y) / 2;
    if (dx || dy)
    {
        v3_input_mouse_move(dx, dy);
        cursor_x += 2 * dx;
        cursor_y += 2 * dy;
    }
}

static void pointer(uint32_t pads_down, uint32_t pads_up)
{
    if (INPUT_CursorActive())
    {
        int x, y;
        INPUT_CursorPosition(&x, &y);
        target_x = x < 0 ? 0 : x >= WIDTH ? WIDTH - 1 : x;
        target_y = y < 0 ? 0 : y >= HEIGHT ? HEIGHT - 1 : y;
    }
    const u8 mouse_down = INPUT_MouseButtonsPressed(), mouse_up = INPUT_MouseButtonsReleased();
    if (click_phase == 0 && ((pads_down & WPAD_BUTTON_A) || (mouse_down & INPUT_MOUSE_LEFT)))
    {
        click_phase = 1;
        click_button = 0;
        v3_input_mouse_move(-WIDTH, -HEIGHT);
        cursor_x = cursor_y = 0;
        return;
    }
    if (click_phase == 1)
    {
        cursor_to(target_x, target_y);
        click_phase = 2;
        return;
    }
    if (click_phase == 2)
    {
        v3_input_mouse_button((unsigned)click_button, 1);
        click_phase = 3;
        return;
    }
    if (click_phase == 3 && ((pads_up & WPAD_BUTTON_A) || (mouse_up & INPUT_MOUSE_LEFT)))
    {
        v3_input_mouse_button((unsigned)click_button, 0);
        click_phase = 0;
    }
    else if (click_phase == 3 && !(INPUT_PadsHeld() & WPAD_BUTTON_A) &&
             !(INPUT_MouseButtonsHeld() & INPUT_MOUSE_LEFT))
    {
        v3_input_mouse_button((unsigned)click_button, 0);
        click_phase = 0;
    }
    if (mouse_down & INPUT_MOUSE_RIGHT)
    {
        v3_input_mouse_button(1, 1);
    }
    if (mouse_up & INPUT_MOUSE_RIGHT)
    {
        v3_input_mouse_button(1, 0);
    }
    cursor_to(target_x, target_y);
}

/* The strongest stick past half way acts as the D-pad. */
static uint32_t stick_directions(void)
{
    float x, y;
    uint32_t held = 0;
    if (INPUT_Stick(INPUT_STICK_LEFT, &x, &y, NULL) > 0.5f)
    {
        held |= x < -0.5f ? WPAD_BUTTON_LEFT : x > 0.5f ? WPAD_BUTTON_RIGHT : 0;
        held |= y < -0.5f ? WPAD_BUTTON_DOWN : y > 0.5f ? WPAD_BUTTON_UP : 0;
    }
    return held;
}

#ifdef V3_WII_SCRIPT
/* Debug builds: timed input as the build machine's V3_SCRIPT ("SECONDS key SCAN DOWN",
 * "SECONDS move DX DY", "SECONDS button N DOWN", "SECONDS quit 0 0", separated by semicolons).
 * Nonzero once the script quits. */
static int run_script(void)
{
    static const char *script = V3_WII_SCRIPT;
    static double late; /* a step the game was too busy to take delays the ones after it */
    const double now = (double)(v3_microseconds() - 1000000u) / 1e6;
    while (*script)
    {
        double at;
        char kind[16];
        int a = 0, b = 0, used = 0;
        if (sscanf(script, " %lf %15s %d %d%n", &at, kind, &a, &b, &used) < 4 || at + late > now)
        {
            return 0;
        }
        if (now - (at + late) > 0.05)
        {
            late = now - at;
        }
        if (!strcmp(kind, "key"))
            v3_input_key((unsigned)a, b);
        else if (!strcmp(kind, "move"))
            v3_input_mouse_move(a, b);
        else if (!strcmp(kind, "button"))
            v3_input_mouse_button((unsigned)a, b);
        else if (!strcmp(kind, "quit"))
            return 1;
        v3_log("script: %s %d %d", kind, a, b);
        script += used;
        while (*script == ' ' || *script == ';')
            ++script;
        /* One step per poll: the game adds up a poll's mouse motion before clamping. */
        return 0;
    }
    return 0;
}
#endif

static int poll(void)
{
#ifdef V3_WII_SCRIPT
    if (run_script())
    {
        return 1;
    }
#endif
    INPUT_Update();
    static uint32_t before;
    const uint32_t held = INPUT_PadsHeld() | stick_directions();
    const uint32_t down = held & ~before, up = before & ~held;
    before = held;
    if (down & WPAD_BUTTON_HOME)
    {
        return 1;
    }
    /* Several buttons may share a key: a key is down while any of them is held. */
    uint8_t want[256] = {0};
    uint8_t touched[256] = {0};
    for (unsigned k = 0; k < sizeof pad_keys / sizeof pad_keys[0]; ++k)
    {
        touched[pad_keys[k].scan_code] |= (down | up) & pad_keys[k].button ? 1 : 0;
        want[pad_keys[k].scan_code] |= held & pad_keys[k].button ? 1 : 0;
    }
    for (unsigned code = 0; code < 256; ++code)
    {
        if (touched[code])
        {
            v3_input_key(code, want[code]);
        }
    }
    for (unsigned code = 0; code < sizeof usb_scan_codes; ++code)
    {
        if (usb_scan_codes[code] && INPUT_KeyPressed((u8)code))
        {
            v3_input_key(usb_scan_codes[code], 1);
        }
        if (usb_scan_codes[code] && INPUT_KeyReleased((u8)code))
        {
            v3_input_key(usb_scan_codes[code], 0);
        }
    }
#ifndef V3_WII_SCRIPT
    pointer(down, up); /* a script's motion would fight the pointer's */
#endif
    return 0;
}

/* --- the game ----------------------------------------------------------------------------- */

static V3Platform platform = {NULL, present, poll, wave_open, wave_write, wave_played};

enum
{
    GAME_STACK = 4 * 1024 * 1024
};

static volatile int game_done;
static int game_code;

static void *game(void *unused)
{
    (void)unused;
    game_code = v3_run(v3_image_bin, v3_image_bin_size, NULL, &platform);
    v3_log("game exited with %d after %u frames", game_code, frames);
    game_done = 1;
    return NULL;
}

int main(int argc, char **argv)
{
    vertrix_app_init(argc, argv);
    SYS_STDIO_Report(true); /* stdout into Dolphin's OSReport log */
#ifdef V3_WII_ENV
    /* Debug builds: the build machine's diagnostic variables, as "NAME=VALUE;NAME=VALUE". */
    {
        static char env[] = V3_WII_ENV;
        for (char *item = strtok(env, ";"); item; item = strtok(NULL, ";"))
        {
            char *equals = strchr(item, '=');
            if (equals)
            {
                *equals = 0;
                setenv(item, equals + 1, 1);
            }
        }
    }
#endif
    video_init();
    LWP_MutexInit(&log_lock, false);
    snprintf(directory, sizeof directory, "%s", vertrix_app_directory(""));
    if (directory[0] == 0)
    {
        snprintf(directory, sizeof directory, "sd:/apps/%s", v3_wii_folder);
    }
    platform.directory = directory;
    if (fatInitDefault())
    {
        char path[96];
        snprintf(path, sizeof path, "%s/%s.log", directory, v3_wii_folder);
        log_file = fopen(path, "w");
    }
    INPUT_Init();
    INPUT_SetScreenSize(WIDTH, HEIGHT);
    INPUT_KeyboardMapClear();
    ASND_Init();
    ASND_Pause(0);
    v3_log("%s for the Wii: %u-line TV mode, %u KB of image", v3_game_title, mode->xfbHeight,
           (unsigned)(v3_image_bin_size >> 10));
    char path[96];
    snprintf(path, sizeof path, "%s/%s", directory, v3_archive);
    FILE *archive = fopen(path, "rb");
    if (!archive)
    {
        v3_log("no %s: copy the game's %s there", path, v3_archive);
    }
    else
    {
        fclose(archive);
    }
    lwp_t thread;
    void *stack = memalign(32, GAME_STACK);
    LWP_CreateThread(&thread, game, NULL, stack, GAME_STACK, 48);
    while (!game_done)
    {
        usleep(100 * 1000);
#ifdef V3_WATCHDOG
        /* Debug builds: when no frame has come for 10 seconds, the host calls since the last
         * report and the latest ones. */
        static unsigned last_frames, still, calls_then;
        still = frames == last_frames ? still + 1 : 0;
        last_frames = frames;
        if (still && still % 100 == 0)
        {
            const unsigned calls = v3_watch_count;
            v3_log("watchdog: no frame for %u s (frame %u), %u host calls since", still / 10,
                   frames, calls - calls_then);
            calls_then = calls;
#ifdef V3_PROF
            sample_report();
#endif
            for (unsigned k = 1; k <= 8 && k <= calls; ++k)
            {
                const V3WatchCall *w = &v3_watch_ring[(calls - k) % V3_WATCH_RING];
                v3_log("watchdog:   %s from %08x", w->name, w->caller);
            }
        }
#endif
    }
    /* Stop the DSP voices and the controller threads before returning to the loader. */
    ASND_Pause(1);
    ASND_End();
    /* WPAD_Shutdown frees the Wii Remote state while the Bluetooth stack can
     * still deliver events for it, which crashes in libogc's __wpad_eventCB.
     * Disconnect the remotes first and let their events drain. */
    for (int ch = 0; ch < WPAD_MAX_WIIMOTES; ch++)
        WPAD_Disconnect(ch);
    usleep(300000);
    INPUT_Shutdown();
    if (log_file)
    {
        FILE *f = log_file;
        log_file = NULL;
        fclose(f);
    }
    vertrix_app_return();
    return game_code;
}
