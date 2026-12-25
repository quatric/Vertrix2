#ifndef V3_WIN32_H
#define V3_WIN32_H

#include "process.h"

#include <stdio.h>

/* Shared between the modules in vertrix3/win32. */

typedef struct
{
    V3Event *event;
} V3EventObject;

uint32_t v3_main_window(void);
void v3_post_message(uint32_t hwnd, uint32_t message, uint32_t wparam, uint32_t lparam);

/* menu_font.c: Vertrix 2's menu letters, redrawn as the game reads its archive. */
void v3_menu_font_open(FILE *f, const char *path);
void v3_menu_font_read(FILE *f, long at, uint8_t *data, uint32_t got);

#endif
