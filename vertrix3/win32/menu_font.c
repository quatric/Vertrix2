/* Vertrix 2's menus in FOT-Rodin: the letter and digit sheets (image\systeme\FontNormal*.bmp, and
 * FontFutur*.bmp, the title menu of v1.2) in the game's own archive are redrawn in memory, and
 * handed to the game in place of the originals as it reads them. The archive on disk is not
 * changed. Cell layout: one-pixel grid lines around cells of 35x30, 18x14 or 13x12
 * (docs/font-load-plan.json, loader 0x43f200 in v2.0). Colours come from each original sheet, row
 * by row, so the highlighted and shaded variants keep theirs. */
#include "runtime.h"
#include "win32.h"

#include <stdlib.h>
#include <string.h>
#include <strings.h>

#include "menu_font_data.h"

#define MAX_SHEETS 32

typedef struct
{
    uint32_t offset;
    uint32_t size;
    uint8_t *bytes;
} Sheet;

static Sheet sheets[MAX_SHEETS];
static int sheet_count;
static FILE *archive;

static uint32_t le32(const uint8_t *p)
{
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* Replaces every glyph of a 24-bit bottom-up BMP sheet; 0 if the picture is not one. */
static int redraw(uint8_t *bmp, uint32_t size, int digits)
{
    if (size < 54 || bmp[0] != 'B' || bmp[1] != 'M' || bmp[28] != 24)
    {
        return 0;
    }
    const uint32_t data = le32(bmp + 10);
    const int width = (int)le32(bmp + 18);
    const int height = (int)le32(bmp + 22);
    const uint32_t stride = ((uint32_t)width * 3u + 3u) & ~3u;
    int cw, ch;
    const uint8_t *masks;
    if (height == 63 || height == 32)
    {
        cw = 35;
        ch = 30;
        masks = &rodin_35x30[0][0];
    }
    else if (height == 16)
    {
        cw = 18;
        ch = 14;
        masks = &rodin_18x14[0][0];
    }
    else if (height == 14)
    {
        cw = 13;
        ch = 12;
        masks = &rodin_13x12[0][0];
    }
    else
    {
        return 0;
    }
    const int count = digits ? 10 : 26;
    const int columns = (width - 1) / (cw + 1);
    if (columns <= 0 || columns * (cw + 1) + 1 != width ||
        (count + columns - 1) / columns * (ch + 1) + 1 != height ||
        data + stride * (uint32_t)height > size)
    {
        return 0;
    }
    masks += (digits ? 26 : 0) * cw * ch;

#define PIXEL(x, y) (bmp + data + (uint32_t)(height - 1 - (y)) * stride + (uint32_t)(x) * 3u)
#define CELL_X(i, x) (1 + (i) % columns * (cw + 1) + (x))
#define CELL_Y(i, y) (1 + (i) / columns * (ch + 1) + (y))

    uint8_t key[3];
    memcpy(key, PIXEL(1, 1), 3);
    uint8_t face[30][3], outline[30][3];
    uint32_t dark[4] = {0}; /* sums of blue, green, red and the pixel count */
    for (int y = 0; y < ch; ++y)
    {
        uint32_t bright[4] = {0}, shade[4] = {0};
        for (int i = 0; i < count; ++i)
        {
            for (int x = 0; x < cw; ++x)
            {
                const uint8_t *p = PIXEL(CELL_X(i, x), CELL_Y(i, y));
                if (!memcmp(p, key, 3))
                {
                    continue;
                }
                uint32_t *sum = p[0] + p[1] + p[2] > 300 ? bright : shade;
                for (int k = 0; k < 3; ++k)
                {
                    sum[k] += p[k];
                    if (sum == shade)
                    {
                        dark[k] += p[k];
                    }
                }
                ++sum[3];
                dark[3] += sum == shade;
            }
        }
        const uint32_t *use = bright[3] ? bright : shade;
        for (int k = 0; k < 3; ++k)
        {
            face[y][k] = use[3] ? (uint8_t)(use[k] / use[3]) : 0;
        }
    }
    for (int y = 0; y < ch; ++y)
    {
        for (int k = 0; k < 3; ++k)
        {
            outline[y][k] = dark[3] ? (uint8_t)(dark[k] / dark[3]) : 0;
        }
    }

    for (int i = 0; i < count; ++i)
    {
        for (int y = 0; y < ch; ++y)
        {
            for (int x = 0; x < cw; ++x)
            {
                const uint8_t m = masks[(i * ch + y) * cw + x];
                memcpy(PIXEL(CELL_X(i, x), CELL_Y(i, y)),
                       m == 2   ? face[y]
                       : m == 1 ? outline[y]
                                : key,
                       3);
            }
        }
    }
#undef PIXEL
#undef CELL_X
#undef CELL_Y
    return 1;
}

/* Reads the archive's directory (version 10: tools/vf_entries.py) and redraws the sheets. */
static void load(FILE *f)
{
    uint8_t head[12];
    if (fread(head, 1, 8, f) != 8 || le32(head) != 10)
    {
        return;
    }
    const uint32_t entries = le32(head + 4);
    for (uint32_t i = 0; i < entries && sheet_count < MAX_SHEETS; ++i)
    {
        char name[260];
        if (fread(head, 1, 12, f) != 12)
        {
            return;
        }
        const uint32_t size = le32(head), offset = le32(head + 4), length = le32(head + 8);
        if (length >= sizeof name || fread(name, 1, length, f) != length)
        {
            return;
        }
        name[length] = 0;
        if ((!strstr(name, "\\FontNormal") && !strstr(name, "\\FontFutur")) || size > 0x20000u)
        {
            continue;
        }
        const long next = ftell(f);
        uint8_t *bytes = malloc(size);
        if (bytes && !fseek(f, (long)offset, SEEK_SET) && fread(bytes, 1, size, f) == size &&
            redraw(bytes, size, strstr(name, "Numbers") != NULL))
        {
            sheets[sheet_count++] = (Sheet){offset, size, bytes};
        }
        else
        {
            free(bytes);
        }
        fseek(f, next, SEEK_SET);
    }
}

void v3_menu_font_open(FILE *f, const char *path)
{
    if (f == archive)
    {
        archive = NULL; /* the pointer of a closed file, used again */
    }
    const size_t n = strlen(path);
    if (strncmp(v3_wii_folder, "vertrix2", 8) || n < 3 || strcasecmp(path + n - 3, ".vf"))
    {
        return;
    }
    archive = f;
    if (!sheet_count)
    {
        load(f);
        fseek(f, 0, SEEK_SET);
        v3_log("menu font: %d sheets redrawn in Rodin", sheet_count);
    }
}

void v3_menu_font_read(FILE *f, long at, uint8_t *data, uint32_t got)
{
    if (f != archive || at < 0)
    {
        return;
    }
    const uint32_t from = (uint32_t)at, to = from + got;
    for (int i = 0; i < sheet_count; ++i)
    {
        const Sheet *s = &sheets[i];
        const uint32_t lo = from > s->offset ? from : s->offset;
        const uint32_t hi = to < s->offset + s->size ? to : s->offset + s->size;
        if (lo < hi)
        {
            memcpy(data + (lo - from), s->bytes + (lo - s->offset), hi - lo);
        }
    }
}
