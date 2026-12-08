/* From the repo root:
 * clang -std=c11 -O2 -Wall -Wextra -Werror tools/tests/test_video_firmware.c -o test_video_firmware.exe
 * ./test_video_firmware.exe [v2/v3 BIN paths ...]
 */
#ifdef _MSC_VER
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <assert.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

enum { ERROR, SUCCESS };
#define SysTick_LOAD_RELOAD_Msk UINT32_C(0x00ffffff)
static uint32_t SystemCoreClock = 128000000U;
static uint32_t frame_tick(void);
static int flash_read_id(uint32_t *id);
static int flash_read(uint32_t offset, void *dst, uint16_t length);
static int flash_start(uint32_t offset, void *dst, uint16_t length);
static int flash_wait(void);
static int LCD_RunPrepare(void);
static int LCD_RunStart(uint16_t x, uint16_t y, uint16_t x1, uint16_t y1);
static int LCD_RunWait(void);
static int LCD_RunQueue(const uint16_t *pixels, uint16_t count);
static int LCD_RunEnd(void);

#define EYJA_DELTA_HOST_TEST
#include "../../firmware/User/main/eyja_delta.c"

static uint8_t nor[FLASH_CAPACITY - EYJA_DELTA_FLASH_BASE];
static uint16_t screen[HEIGHT][WIDTH];
static uint32_t used, simulated_ticks, render_delay;
static unsigned lcd_x, lcd_y, lcd_left, lcd_right, lcd_bottom;
static unsigned full_draws, renders[2][5];
static int lcd_open, nor_pending;

static uint32_t frame_tick(void)
{
    simulated_ticks += 4096U;
    return -simulated_ticks & SysTick_LOAD_RELOAD_Msk;
}

static int flash_read_id(uint32_t *id)
{
    *id = UINT32_C(0xc84018);
    return 0;
}

static int flash_read(uint32_t offset, void *dst, uint16_t length)
{
    assert(!nor_pending && offset <= used && length <= used - offset);
    memcpy(dst, nor + offset, length);
    return 0;
}

static int flash_start(uint32_t offset, void *dst, uint16_t length)
{
    int result = flash_read(offset, dst, length);
    nor_pending = 1;
    return result;
}

static int flash_wait(void)
{
    nor_pending = 0;
    return 0;
}

static int LCD_RunPrepare(void)
{
    simulated_ticks += render_delay;
    return SUCCESS;
}

static int LCD_RunStart(uint16_t x, uint16_t y, uint16_t x1, uint16_t y1)
{
    assert(!lcd_open && x <= x1 && x1 < WIDTH && y <= y1 && y1 < HEIGHT);
    lcd_open = 1;
    lcd_x = lcd_left = x;
    lcd_y = y;
    lcd_right = x1;
    lcd_bottom = y1;
    if (x == 0 && y == 0 && x1 == WIDTH - 1 && y1 == HEIGHT - 1) {
        full_draws++;
        if (eyja_delta_stats.clip < 2 && eyja_delta_stats.frame < 5)
            renders[eyja_delta_stats.clip][eyja_delta_stats.frame]++;
    }
    return SUCCESS;
}

static int LCD_RunWait(void) { return SUCCESS; }

static int LCD_RunQueue(const uint16_t *pixels, uint16_t count)
{
    assert(lcd_open);
    while (count-- != 0U) {
        assert(lcd_y <= lcd_bottom);
        screen[lcd_y][lcd_x++] = *pixels++;
        if (lcd_x > lcd_right) {
            lcd_x = lcd_left;
            lcd_y++;
        }
    }
    return SUCCESS;
}

static int LCD_RunEnd(void)
{
    lcd_open = 0;
    return SUCCESS;
}

static void put32(uint32_t offset, uint32_t value)
{
    for (unsigned i = 0; i < 4; i++)
        nor[offset + i] = (uint8_t)(value >> (8 * i));
}

static void put16(uint32_t offset, unsigned value)
{
    nor[offset] = (uint8_t)value;
    nor[offset + 1] = (uint8_t)(value >> 8);
}

static uint32_t clip_entry(unsigned action) { return CLIP_OFFSET + action * CLIP_BYTES; }

static uint32_t frame_entry(unsigned action, uint32_t frame)
{
    return read_u32(nor + clip_entry(action) + 8) + frame * FRAME_BYTES;
}

static void set_frame(unsigned action, uint32_t frame, uint32_t offset, uint32_t flags)
{
    uint32_t pos = frame_entry(action, frame);
    put32(pos, offset);
    put32(pos + 4, flags);
}

static void init_pack(uint32_t version, uint32_t fps, uint32_t flags,
                      const uint32_t *counts, unsigned actions)
{
    memset(nor, 0, used);
    memset((void *)&eyja_delta_stats, 0, sizeof(eyja_delta_stats));
    memset(renders, 0, sizeof(renders));
    simulated_ticks = full_draws = render_delay = 0;
    memcpy(nor, "EYJADLT1", 8);
    put32(8, version);
    put32(12, WIDTH);
    put32(16, HEIGHT);
    put32(20, fps);
    put32(24, BATCH_ROWS);
    put32(28, actions);
    put32(32, 2);
    put32(36, PALETTE_OFFSET);
    put32(40, CLIP_OFFSET);
    put32(52, flags);
    put16(PALETTE_OFFSET + 2, 0xf800);
    used = CLIP_OFFSET + actions * CLIP_BYTES;
    for (unsigned i = 0; i < actions; i++) {
        uint64_t duration = (uint64_t)counts[i] * 1000000U / fps;
        put32(clip_entry(i), i);
        put32(clip_entry(i) + 4, counts[i]);
        put32(clip_entry(i) + 8, used);
        put32(clip_entry(i) + 12, version == 1 || duration > UINT32_MAX ? 0 : (uint32_t)duration);
        used += counts[i] * FRAME_BYTES;
    }
}

static uint32_t crc_update(uint32_t crc, const uint8_t *bytes, size_t size)
{
    while (size-- != 0) {
        crc ^= *bytes++;
        for (unsigned bit = 0; bit < 8; bit++)
            crc = (crc >> 1) ^ ((crc & 1U) ? UINT32_C(0xedb88320) : 0U);
    }
    return crc;
}

static void seal_pack(void)
{
    put32(44, used);
    put32(48, crc_update(UINT32_MAX, nor + HEADER_BYTES, used - HEADER_BYTES) ^ UINT32_MAX);
}

static void add_key(unsigned action, uint32_t frame, unsigned index,
                    uint16_t new_color, int compressed)
{
    uint32_t start = used;
    uint32_t flags = KEY_FLAG;
    if (new_color != 0) {
        flags |= PALETTE_FLAG;
        put16(used + 2 * index, new_color);
        used += 2 * PALETTE_ENTRIES;
    }
    if (compressed) {
        uint32_t table = used;
        flags |= COMPRESSED_KEY_FLAG;
        used += BLOCK_TABLE_BYTES;
        for (unsigned block = 0; block < BATCH_COUNT; block++) {
            if (block % 2U == 0U) {
                /* One literal, a 1434-byte match, then the final five literals. */
                uint8_t lz4[] = {0x1f, index, 1, 0, 255, 255, 255, 255, 255, 140,
                                 0x50, index, index, index, index, index};
                put16(table + 2 * block, BATCH_LZ4_FLAG | sizeof(lz4));
                memcpy(nor + used, lz4, sizeof(lz4));
                used += sizeof(lz4);
            } else {
                put16(table + 2 * block, BATCH_PIXELS);
                memset(nor + used, index, BATCH_PIXELS);
                used += BATCH_PIXELS;
            }
        }
    } else {
        memset(nor + used, index, KEY_BYTES);
        used += KEY_BYTES;
    }
    set_frame(action, frame, start, flags | (used - start));
}

static uint32_t add_delta(unsigned action, uint32_t frame, unsigned x)
{
    uint32_t start = used;
    const uint8_t run[] = {1, x, 1, 0, 0, 0, 0, 0, 0};
    put16(used, sizeof(run));
    used += BLOCK_TABLE_BYTES;
    memcpy(nor + used, run, sizeof(run));
    used += sizeof(run);
    set_frame(action, frame, start, used - start);
    return start;
}

static EyjaDeltaStatus render(unsigned action, uint32_t frame)
{
    Frame entry;
    EyjaDeltaStatus result = read_frame(action, frame, &entry);
    return result == EYJA_DELTA_OK ? draw_frame(&entry) : result;
}

static void check_uniform(uint16_t color)
{
    for (unsigned y = 0; y < HEIGHT; y++)
        for (unsigned x = 0; x < WIDTH; x++)
            assert(screen[y][x] == color);
}

static void check_video_cycle(unsigned flags)
{
    const uint32_t counts[] = {5, 2};
    FramePeriod periods;
    FrameClock clock = {.tick_hz = SystemCoreClock / 8U};

    init_pack(4, 24, flags, counts, 2);
    add_key(0, 0, 1, 0, 0);
    add_delta(0, 1, WIDTH - 1);
    add_key(0, 3, 2, 0x07e0, 1);
    add_key(0, 4, 3, 0x001f, 0);
    add_key(1, 0, 3, 0, 1);
    if (flags)
        add_key(1, 1, 1, 0xf800, 0);
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK);
    assert(render(0, 0) == EYJA_DELTA_OK);
    check_uniform(0xf800);
    assert(render(0, 1) == EYJA_DELTA_OK);
    assert(screen[0][WIDTH - 1] == 0 && screen[0][WIDTH - 2] == 0xf800);
    assert(render(0, 2) == EYJA_DELTA_OK && screen[0][WIDTH - 1] == 0);
    assert(render(0, 3) == EYJA_DELTA_OK);
    check_uniform(0x07e0);
    assert(render(0, 4) == EYJA_DELTA_OK && render(1, 0) == EYJA_DELTA_OK);
    check_uniform(0x001f);

    assert(load_package() == EYJA_DELTA_OK && render(0, 0) == EYJA_DELTA_OK);
    memset(renders, 0, sizeof(renders));
    full_draws = 0;
    clock.last_sample = clock.scheduled = frame_tick();
    uint32_t initial_tick = clock.scheduled;
    assert(period_init(&periods, &clips[0], clock.tick_hz, package_fps));

    for (unsigned i = 1; i <= 4; i++) {
        assert(play_video_cycle(&clock, &periods, i == 1 || flags) == EYJA_DELTA_OK);
        uint32_t ticks = (uint32_t)((uint64_t)clock.tick_hz * 7 * i / 24);
        assert(clock.scheduled == ((initial_tick - ticks) & SysTick_LOAD_RELOAD_Msk));
        assert(eyja_delta_stats.frames == 7 * i && eyja_delta_stats.deadline_misses == 0);
        assert(eyja_delta_stats.clip == 1 && eyja_delta_stats.frame == 1);
        check_uniform(flags ? 0xf800 : 0x001f);
        if (flags)
            assert(memcmp(palette, nor + PALETTE_OFFSET, sizeof(palette)) == 0);
    }
    assert(renders[0][0] == (flags ? 0U : 3U));
    assert(renders[0][3] == 4 && renders[0][4] == 4 && renders[1][0] == 4);
    assert(renders[1][1] == (flags ? 4U : 0U));
}

static void check_long_and_limits(void)
{
    uint32_t counts[MAX_CLIP_COUNT];
    for (unsigned i = 0; i < MAX_CLIP_COUNT; i++)
        counts[i] = 2;
    counts[0] = 4300; /* >1024 frames, and >UINT32_MAX microseconds at 1 FPS. */
    init_pack(4, 1, 0, counts, MAX_CLIP_COUNT);
    add_key(0, 0, 1, 0, 0);
    uint32_t anchor = read_u32(nor + frame_entry(0, 0));
    for (unsigned i = 1; i < MAX_CLIP_COUNT; i++)
        set_frame(i, 0, anchor, KEY_FLAG | KEY_BYTES);
    add_delta(0, 4298, WIDTH - 1);
    add_key(0, 4299, 0, 0, 1);
    seal_pack();
    assert(read_u32(nor + clip_entry(0) + 12) == 0);
    assert(load_package() == EYJA_DELTA_OK && render(0, 0) == EYJA_DELTA_OK);
    assert(render(0, 1024) == EYJA_DELTA_OK && render(0, 4298) == EYJA_DELTA_OK);
    assert(screen[0][WIDTH - 1] == 0 && screen[0][0] == 0xf800);
    assert(render(0, 4299) == EYJA_DELTA_OK && render(0, 4300) == EYJA_DELTA_BAD_FRAME);
    check_uniform(0);
    FramePeriod period;
    assert(period_init(&period, &clips[0], 16000000, 1));
    assert(render(0, 0) == EYJA_DELTA_OK);
    FrameClock clock = {.tick_hz = 16000000};
    uint32_t start = clock.last_sample = clock.scheduled = frame_tick();
    uint32_t slots = counts[0] + (MAX_CLIP_COUNT - 1) * 2;
    assert(play_video_cycle(&clock, &period, 1) == EYJA_DELTA_OK);
    assert(eyja_delta_stats.frames == slots && eyja_delta_stats.deadline_misses == 0);
    assert(eyja_delta_stats.fps_x100 == 100);
    assert(clock.scheduled == ((start - slots * clock.tick_hz) & SysTick_LOAD_RELOAD_Msk));
    put32(clip_entry(0) + 12, 1);
    seal_pack();
    assert(load_package() == EYJA_DELTA_BAD_PACKAGE);
}

static void check_invalid(void)
{
    const uint32_t counts[] = {4, 2};
    FramePeriod period;
    FrameClock clock = {.tick_hz = SystemCoreClock / 8U};
    init_pack(4, 60, 0, counts, 2);
    add_key(0, 0, 1, 0, 0);
    uint32_t delta = add_delta(0, 1, WIDTH - 1);
    add_key(0, 2, 2, 0x07e0, 1);
    add_key(1, 0, 1, 0, 0);
    uint32_t key = read_u32(nor + frame_entry(0, 2));
    uint32_t key_table = key + 2 * PALETTE_ENTRIES;
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK);

    /* Overrunning a draw deadline must still process following deltas and holds. */
    assert(render(0, 0) == EYJA_DELTA_OK);
    render_delay = 300000;
    clock.last_sample = clock.scheduled = frame_tick();
    assert(period_init(&period, &clips[0], clock.tick_hz, package_fps));
    assert(play_video_cycle(&clock, &period, 1) == EYJA_DELTA_OK);
    assert(eyja_delta_stats.frames == 6 && eyja_delta_stats.deadline_misses == 3);
    render_delay = 0;
    assert(load_package() == EYJA_DELTA_OK);

    static const uint32_t bad_headers[][2] = {
        {8, 5}, {12, 239}, {16, 0}, {20, 0}, {20, 61}, {24, 5},
        {28, 0}, {28, 19}, {32, 257}, {36, 65}, {40, 575},
        {44, CLIP_OFFSET}, {44, sizeof(nor) + 1}, {52, 2}, {56, 1}, {60, 1},
        {CLIP_OFFSET + 4, UINT32_MAX}, {CLIP_OFFSET + 8, UINT32_MAX},
        {CLIP_OFFSET + 12, 0}, {CLIP_OFFSET + CLIP_BYTES, 0}
    };
    for (unsigned i = 0; i < sizeof(bad_headers) / sizeof(bad_headers[0]); i++) {
        uint32_t offset = bad_headers[i][0];
        uint32_t saved = read_u32(nor + offset);
        put32(offset, bad_headers[i][1]);
        assert(load_package() == EYJA_DELTA_BAD_PACKAGE);
        put32(offset, saved);
    }

    uint32_t table1 = read_u32(nor + clip_entry(1) + 8);
    put32(clip_entry(1) + 8, frame_entry(0, 0));
    seal_pack();
    assert(load_package() == EYJA_DELTA_BAD_PACKAGE);
    put32(clip_entry(1) + 8, table1);
    nor[delta + BLOCK_TABLE_BYTES + 3] ^= 1;
    seal_pack();
    nor[delta + BLOCK_TABLE_BYTES + 3] ^= 1;
    assert(load_package() == EYJA_DELTA_BAD_PACKAGE); /* Structurally valid tampering. */

    uint32_t record = frame_entry(0, 1);
    uint32_t size = read_u32(nor + record + 4);
    const uint32_t bad_records[][2] = {
        {delta, PALETTE_FLAG | BLOCK_TABLE_BYTES}, {delta, COMPRESSED_KEY_FLAG | BLOCK_TABLE_BYTES},
        {delta, KEY_FLAG | PALETTE_FLAG | 512}, {delta, UINT32_C(0x10000000)},
        {frame_entry(1, 0), size}, {UINT32_MAX, size}, {used - 1U, size}, {used + 1U, 0}
    };
    for (unsigned i = 0; i < sizeof(bad_records) / sizeof(bad_records[0]); i++) {
        set_frame(0, 1, bad_records[i][0], bad_records[i][1]);
        seal_pack();
        assert(load_package() == EYJA_DELTA_OK && render(0, 1) == EYJA_DELTA_BAD_FRAME);
    }
    set_frame(0, 1, delta, size);
    nor[delta + BLOCK_TABLE_BYTES + 1] = WIDTH;
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 1) == EYJA_DELTA_BAD_FRAME);
    nor[delta + BLOCK_TABLE_BYTES + 1] = WIDTH - 1;
    nor[delta + BLOCK_TABLE_BYTES + 3] = 2;
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 1) == EYJA_DELTA_BAD_FRAME);

    put16(key_table, BATCH_LZ4_FLAG | (STORED_BYTES + 1));
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 2) == EYJA_DELTA_BAD_FRAME);
    put16(key_table, BATCH_LZ4_FLAG | 16);
    nor[key_table + BLOCK_TABLE_BYTES + 9] = 139; /* Valid LZ4, wrong output length. */
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 2) == EYJA_DELTA_BAD_FRAME);
    nor[key_table + BLOCK_TABLE_BYTES + 2] = 0; /* Invalid LZ4 offset. */
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 2) == EYJA_DELTA_BAD_FRAME);
    set_frame(0, 0, key, 0);
    seal_pack();
    assert(load_package() == EYJA_DELTA_BAD_FRAME);
}

static void check_v1(void)
{
    uint32_t counts[LEGACY_CLIP_COUNT];
    for (unsigned i = 0; i < LEGACY_CLIP_COUNT; i++)
        counts[i] = i == 0 ? 4 * LEGACY_FPS + 1 : 2;
    init_pack(1, LEGACY_FPS, 0, counts, LEGACY_CLIP_COUNT);
    add_key(0, 0, 1, 0, 0);
    for (unsigned i = 1; i < LEGACY_CLIP_COUNT; i++)
        set_frame(i, 0, read_u32(nor + frame_entry(0, 0)), KEY_FLAG | KEY_BYTES);
    uint32_t start = used;
    put16(used, BITMAP_BYTES + 1);
    used += BLOCK_TABLE_BYTES;
    nor[used] = 1;
    used += BITMAP_BYTES + 1;
    set_frame(0, 1, start, used - start);
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK && render(0, 0) == EYJA_DELTA_OK);
    assert(render(0, 1) == EYJA_DELTA_OK && screen[0][0] == 0 && screen[0][1] == 0xf800);
    FrameClock clock = {.tick_hz = SystemCoreClock / 8U};
    clock.last_sample = clock.scheduled = frame_tick();
    assert(play_clip(0, &clock) == EYJA_DELTA_OK && eyja_delta_stats.frames == 120);
    puts("v1 synthetic: bitmap delta and 120 timed frames");
}

static void check_real_pack(const char *path)
{
    FILE *file = fopen(path, "rb");
    assert(file != NULL);
    used = (uint32_t)fread(nor, 1, sizeof(nor), file);
    assert(fgetc(file) == EOF && !ferror(file));
    assert(fclose(file) == 0);
    assert(load_package() == EYJA_DELTA_OK);
    assert(package_size == used);
    unsigned frames = 0, active = 0;
    uint32_t display_crc = UINT32_MAX;
    for (unsigned action = 0; action < clip_count; action++) {
        if (clips[action].frames != 0)
            active++;
        for (uint32_t frame = 0; frame < clips[action].frames; frame++) {
            EyjaDeltaStatus result = render(action, frame);
            if (result != EYJA_DELTA_OK)
                fprintf(stderr, "%s: clip %u frame %u status %d\n", path, action, frame, result);
            assert(result == EYJA_DELTA_OK);
            if (package_version == VIDEO_VERSION)
                display_crc = crc_update(display_crc, (const uint8_t *)screen, sizeof(screen));
            frames++;
        }
    }
    printf("v%u: %s (%u bytes, %u clips, %u frames)\n", package_version, path, used, active, frames);
    if (package_version == VIDEO_VERSION)
        printf("RGB565 frame stream CRC32: %08x\n", (unsigned)(display_crc ^ UINT32_MAX));
}

int main(int argc, char **argv)
{
    check_video_cycle(0);
    check_video_cycle(VIDEO_LOOP_SEAMLESS);
    check_long_and_limits();
    check_invalid();
    puts("v4: parser, CRC, decode, bounds, timing, multi-clip loops, 4300 frames");
    check_v1();
    for (int i = 1; i < argc; i++)
        check_real_pack(argv[i]);
    return 0;
}
