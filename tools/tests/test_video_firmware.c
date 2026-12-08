/* From the repo root:
 * Build with clang -std=c11 -O2 -Wall -Wextra -Werror.
 * Pass optional EYJADLT1 BIN paths for entry and whole-package rendering checks.
 * --two-clip-entry-only runs the dispatch regression in isolation.
 */
#ifdef _MSC_VER
#define _CRT_SECURE_NO_WARNINGS
#endif
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { ERROR, SUCCESS };
#define SysTick_LOAD_RELOAD_Msk UINT32_C(0x00ffffff)
#define SysTick_CTRL_ENABLE_Msk UINT32_C(1)
#define SPI0 UINT32_C(0x40013000)

static volatile struct {
    uint32_t CTRL, LOAD, VAL;
} host_systick;
#define SysTick (&host_systick)

static void RCU_Init(void);
static void SystemCoreClockUpdate(void);
static void systick_config(void);
static void Hardware_SPI0_Init(void);
static void spi_prescale_4(uint32_t spi);
static void TFT_LCD_Init(void);
static void TFT_LCD_LED(int on);
static void flash_init(void);
static void __WFI(void);
static uint32_t graph_seed(void);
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
#ifndef EYJA_DELTA_TEST_SOURCE
#define EYJA_DELTA_TEST_SOURCE "../../firmware/User/main/eyja_delta.c"
#endif
#include EYJA_DELTA_TEST_SOURCE

static uint8_t nor[FLASH_CAPACITY - EYJA_DELTA_FLASH_BASE];
static uint16_t screen[HEIGHT][WIDTH];
static uint32_t used, simulated_ticks, render_delay;
static unsigned lcd_x, lcd_y, lcd_left, lcd_right, lcd_bottom;
static unsigned full_draws, renders[2][5];
static int lcd_open, nor_pending;

enum { HOST_TICK_STEP = 4096 };
#define HOST_GRAPH_SEED UINT32_C(0x12345678)
typedef struct {
    uint32_t clip, frame, tick, sequence_count, sequence_clip;
    unsigned full_redraws, pixels;
    uint16_t first, right;
} TimedSlot;

static TimedSlot *trace;
static jmp_buf entry_exit;
static unsigned trace_limit, trace_count, last_full_draws, last_writes, lcd_writes;
static unsigned graph_seed_calls, hash_period;
static int halted_in_wfi, entry_started;
static uint32_t entry_crc, entry_lap_crc[2];

static uint32_t crc_update(uint32_t crc, const uint8_t *bytes, size_t size);

static void RCU_Init(void) {}
static void SystemCoreClockUpdate(void) {}
static void systick_config(void) {}
static void Hardware_SPI0_Init(void) {}
static void spi_prescale_4(uint32_t spi) { (void)spi; }
static void TFT_LCD_Init(void) {}
static void TFT_LCD_LED(int on) { (void)on; }
static void flash_init(void) {}

static void __WFI(void)
{
    assert(trace_limit != 0);
    halted_in_wfi = 1;
    longjmp(entry_exit, 1);
}

static uint32_t graph_seed(void)
{
    graph_seed_calls++;
    return HOST_GRAPH_SEED;
}

static uint32_t frame_tick(void)
{
    if (trace_limit != 0) {
        assert(SysTick->CTRL == SysTick_CTRL_ENABLE_Msk && SysTick->LOAD == SysTick_LOAD_RELOAD_Msk);
        if (!entry_started) {
            /* Exclude the boot anchor from the first timed slot's draw count. */
            assert(full_draws == 1 && lcd_writes == KEY_BYTES);
            last_full_draws = full_draws;
            last_writes = lcd_writes;
            entry_started = 1;
        }
        /* The render and transfers have finished when the production frame counter advances. */
        if (eyja_delta_stats.frames != trace_count) {
            assert(eyja_delta_stats.frames == trace_count + 1 && !lcd_open && !nor_pending);
            uint32_t sequence_count = eyja_delta_stats.sequence_count;
            trace[trace_count++] = (TimedSlot){
                .clip = eyja_delta_stats.clip, .frame = eyja_delta_stats.frame, .tick = simulated_ticks,
                .sequence_count = sequence_count,
                .sequence_clip = sequence_count == 0 ? UINT32_MAX :
                                 eyja_delta_stats.sequence[(sequence_count - 1) % EYJA_DELTA_SEQUENCE_LENGTH],
                .full_redraws = full_draws - last_full_draws, .pixels = lcd_writes - last_writes,
                .first = screen[0][0], .right = screen[0][WIDTH - 1]
            };
            last_full_draws = full_draws;
            last_writes = lcd_writes;
            if (hash_period != 0) {
                entry_crc = crc_update(entry_crc, (const uint8_t *)screen, sizeof(screen));
                if (trace_count % hash_period == 0) {
                    entry_lap_crc[trace_count / hash_period - 1] = entry_crc ^ UINT32_MAX;
                    entry_crc = UINT32_MAX;
                }
            }
            if (trace_count == trace_limit)
                longjmp(entry_exit, 1);
        }
    }
    simulated_ticks += HOST_TICK_STEP;
    SysTick->VAL = -simulated_ticks & SysTick_LOAD_RELOAD_Msk;
    return SysTick->VAL;
}

static int run_from_entry(const char *name, unsigned slots, unsigned hash_slots_per_lap)
{
    assert(slots != 0 && !lcd_open && !nor_pending);
    free(trace);
    trace = calloc(slots, sizeof(*trace));
    if (trace == NULL) {
        fprintf(stderr, "%s: cannot allocate trace for %u slots\n", name, slots);
        return 0;
    }
    memset((void *)&eyja_delta_stats, 0, sizeof(eyja_delta_stats));
    memset(screen, 0, sizeof(screen));
    SysTick->CTRL = SysTick->LOAD = SysTick->VAL = 0;
    graph_seed_calls = trace_count = simulated_ticks = full_draws = render_delay = 0;
    lcd_writes = last_writes = last_full_draws = 0;
    halted_in_wfi = entry_started = 0;
    hash_period = hash_slots_per_lap;
    assert(hash_period == 0 || slots == 2 * hash_period);
    memset(entry_lap_crc, 0, sizeof(entry_lap_crc));
    entry_crc = UINT32_MAX;
    trace_limit = slots;
    if (setjmp(entry_exit) == 0) {
        EyjaDelta_Run();
        assert(0 && "EyjaDelta_Run returned");
    }
    trace_limit = 0;
    if (halted_in_wfi || trace_count != slots || eyja_delta_stats.errors != 0) {
        fprintf(stderr, "%s: EyjaDelta_Run stopped with %s (status=%u, errors=%u, slots=%u/%u)\n",
                name, eyja_delta_stats.status == EYJA_DELTA_BAD_PACKAGE ? "BAD_PACKAGE" : "firmware error",
                eyja_delta_stats.status, eyja_delta_stats.errors, trace_count, slots);
        return 0;
    }
    assert(eyja_delta_stats.status == EYJA_DELTA_OK);
    return 1;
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
    lcd_writes += count;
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

/* Three passes exercise boot and two actual returns from the final slot. */
static int check_video_entry(unsigned actions, unsigned flags)
{
    const uint32_t counts[] = {5, 2};
    const uint16_t red = 0xf800, green = 0x07e0, blue = 0x001f;
    const unsigned cycle_slots = actions == 1 ? 5 : 7;
    const char *name = actions == 1 ? (flags ? "v4 one-clip seamless" : "v4 one-clip normal")
                                    : (flags ? "v4 two-clip seamless" : "v4 two-clip normal");
    init_pack(4, 24, flags, counts, actions);
    add_key(0, 0, 1, 0, 0);
    add_delta(0, 1, WIDTH - 1);
    add_key(0, 3, 2, green, 1);
    if (actions == 2) {
        add_key(0, 4, 3, blue, 0);
        add_key(1, 0, 3, 0, 1);
    }
    if (flags)
        add_key(actions - 1, actions == 1 ? 4 : 1, 1, red, 0);
    seal_pack();
    if (!run_from_entry(name, cycle_slots * 3, 0))
        return 0;
    assert(!graph_seed_calls && eyja_delta_stats.sequence_count == 0);
    assert(eyja_delta_stats.deadline_misses == 0);
    for (unsigned pass = 0; pass < 3; pass++) {
        unsigned redraw_first = pass != 0 && flags == 0;
        unsigned last = cycle_slots - 1;
        const uint16_t colors[] = {red, red, red, green, actions == 2 ? blue : flags ? red : green,
                                   blue, flags ? red : blue};
        const unsigned redraws[] = {redraw_first, 0, 0, 1, actions == 2 || flags, 1, flags != 0};
        const TimedSlot *slots = &trace[pass * cycle_slots];
        for (unsigned i = 0; i < cycle_slots; i++) {
            assert(slots[i].clip == (i >= 5) && slots[i].frame == (i >= 5 ? i - 5 : i));
            assert(slots[i].first == colors[i] && slots[i].right == (i == 1 || i == 2 ? 0 : colors[i]));
            assert(slots[i].full_redraws == redraws[i]);
            assert(slots[i].pixels == (redraws[i] ? KEY_BYTES : i == 1 ? 1U : 0U));
        }
        assert(slots[last].first == (flags ? red : actions == 1 ? green : blue));
    }
    printf("%s: %u slots, 2 wraps, clip 0 frame 0 redraws %u/%u/%u (first pass/after each wrap), full draws incl. boot %u\n",
           name, trace_count, trace[0].full_redraws, trace[cycle_slots].full_redraws,
           trace[2 * cycle_slots].full_redraws, full_draws);
    return 1;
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

static void check_video_laps(const char *name, unsigned frames, int hash_pixels)
{
    assert(run_from_entry(name, 2 * frames, hash_pixels ? frames : 0));
    assert(!graph_seed_calls && eyja_delta_stats.sequence_count == 0);
    for (unsigned lap = 0; lap < 2; lap++) {
        unsigned pos = lap * frames;
        for (unsigned action = 0; action < clip_count; action++)
            for (uint32_t frame = 0; frame < clips[action].frames; frame++, pos++)
                assert(trace[pos].clip == action && trace[pos].frame == frame);
        assert(pos == (lap + 1) * frames);
    }
    assert(trace[0].full_redraws == 0);
    assert(trace[frames].full_redraws == ((video_flags & VIDEO_LOOP_SEAMLESS) == 0));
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

    check_video_laps("long v4 hold package", slots, 0);
    assert(trace_count == 2 * slots && eyja_delta_stats.deadline_misses == 0);
    for (unsigned lap = 0; lap < 2; lap++) {
        const TimedSlot *first_clip = &trace[lap * slots];
        assert(first_clip[1024].first == 0xf800 && first_clip[1024].right == 0xf800);
        assert(first_clip[1024].pixels == 0);
        assert(first_clip[4298].right == 0 && first_clip[4298].pixels == 1);
        assert(first_clip[4299].first == 0 && first_clip[4299].full_redraws == 1);
    }
    printf("v4 long entry: first clip %u frames, two laps of %u slots (%u traced); order and late draws checked without pixel CRC\n",
           counts[0], slots, trace_count);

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

static void check_legacy_entry(const char *name, unsigned actions)
{
    /* Expected intro order. Twelve-clip packs end at 5, eighteen-clip packs at 17. */
    static const unsigned expected_intro[] = {6, 7, 8, 9, 10, 11, 1, 2, 4, 3, 5, 12, 13, 14, 15, 16, 17};
    assert(actions == 12 || actions == 18);
    unsigned intro_slots = 0;
    for (unsigned i = 1; i < actions; i++)
        intro_slots += clips[i].frames - 1;
    unsigned idle_slots = clips[0].frames - 1;
    assert(run_from_entry(name, intro_slots + 2 * idle_slots + 1, 0));
    assert(clip_count == actions && !graph_seed_calls && eyja_delta_stats.sequence_count == 0);
    unsigned pos = 0;
    for (unsigned i = 0; i < actions - 1; i++) {
        unsigned action = expected_intro[i];
        for (uint32_t frame = 1; frame < clips[action].frames; frame++, pos++)
            assert(trace[pos].clip == action && trace[pos].frame == frame && !trace[pos].full_redraws);
    }
    assert(pos == intro_slots && trace[0].clip == 6 && trace[0].frame == 1);
    do {
        assert(trace_count - pos >= idle_slots);
        for (unsigned i = 1; i <= idle_slots; i++, pos++)
            assert(trace[pos].clip == 0 && trace[pos].frame == i);
    } while (pos < trace_count && trace[pos].clip == 0);
    assert(pos < trace_count && trace[pos].clip > 0 && trace[pos].clip < actions && trace[pos].frame == 1);
    assert(trace[pos].clip != expected_intro[actions - 2]);
    printf("%s: v%u entry clip %u frame %u, %u-clip intro, then idle and random clip %u\n",
           name, package_version, trace[0].clip, trace[0].frame, actions, trace[pos].clip);
}

static void check_graph_entry(const char *name, unsigned slots)
{
    assert(run_from_entry(name, slots, 0));
    assert(graph_seed_calls == 1 && eyja_delta_stats.startup_seed == HOST_GRAPH_SEED);
    assert(trace[0].sequence_count == 1 && trace[0].frame == 1 && trace[0].clip <= 1);
    for (unsigned i = 0; i < slots; i++) {
        const TimedSlot *slot = &trace[i];
        assert(slot->clip == slot->sequence_clip && slot->clip < clip_count);
        assert(slot->frame > 0 && slot->frame < clips[slot->clip].frames);
        if (i == 0)
            continue;
        const TimedSlot *previous = &trace[i - 1];
        if (slot->sequence_count == previous->sequence_count) {
            assert(slot->clip == previous->clip && slot->frame == previous->frame + 1);
        } else {
            assert(slot->sequence_count == previous->sequence_count + 1 && slot->frame == 1);
            assert(previous->frame == clips[previous->clip].frames - 1);
        }
    }
    assert(eyja_delta_stats.sequence_count >= 2);
    printf("%s: v3 graph entry seed 0x%08x, sequence[0]=%u, %u clips started, %u slots checked\n",
           name, (unsigned)eyja_delta_stats.startup_seed, trace[0].sequence_clip,
           eyja_delta_stats.sequence_count, trace_count);
}

static void check_v2(unsigned actions)
{
    uint32_t counts[MAX_CLIP_COUNT];
    for (unsigned i = 0; i < actions; i++)
        counts[i] = i == 0 ? 4 * TIMED_FPS + 1 : 2;
    init_pack(2, TIMED_FPS, 0, counts, actions);
    add_key(0, 0, 1, 0, 0);
    uint32_t anchor = read_u32(nor + frame_entry(0, 0));
    for (unsigned i = 0; i < actions; i++) {
        put32(clip_entry(i) + 12, (counts[i] - 1U) * 25000U);
        set_frame(i, 0, anchor, KEY_FLAG | KEY_BYTES);
    }
    put32(clip_entry(6) + 12, 31250);
    seal_pack();
    assert(load_package() == EYJA_DELTA_OK);
    check_legacy_entry("synthetic", actions);

    uint32_t ticks = trace[1].tick - trace[0].tick;
    const uint32_t expected = 31250U * (SystemCoreClock / 8U / 1000000U);
    assert(ticks + HOST_TICK_STEP >= expected && ticks <= expected + HOST_TICK_STEP);
    printf("v2 two-frame clip 6: unsigned frames-1 divisor 1, period %u ticks (%u observed, step %u)\n",
           expected, ticks, HOST_TICK_STEP);
}

static void check_v3(void)
{
    uint32_t counts[GRAPH_CLIP_COUNT];
    for (unsigned i = 0; i < GRAPH_CLIP_COUNT; i++)
        counts[i] = 2;
    init_pack(GRAPH_VERSION, TIMED_FPS, 0, counts, GRAPH_CLIP_COUNT);
    add_key(0, 0, 1, 0, 0);
    uint32_t anchor = read_u32(nor + frame_entry(0, 0));
    for (unsigned i = 0; i < GRAPH_CLIP_COUNT; i++) {
        put32(clip_entry(i) + 12, GRAPH_PERIOD_US);
        set_frame(i, 0, anchor, KEY_FLAG | KEY_BYTES);
    }
    seal_pack();
    check_graph_entry("synthetic", 8);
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
    check_legacy_entry("synthetic", 12);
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
    if (package_version == VIDEO_VERSION) {
        uint32_t want_crc = display_crc ^ UINT32_MAX;
        printf("RGB565 frame stream CRC32: %08x\n", (unsigned)want_crc);
        check_video_laps(path, frames, 1);
        assert(entry_lap_crc[0] == want_crc && entry_lap_crc[1] == want_crc);
        printf("v4 real entry (%s): two laps of %u slots, RGB565 CRC32 %08x/%08x, clip 0 frame 0 redraws %u/%u\n",
               video_flags & VIDEO_LOOP_SEAMLESS ? "seamless" : "normal", frames, (unsigned)entry_lap_crc[0], (unsigned)entry_lap_crc[1],
               trace[0].full_redraws, trace[frames].full_redraws);
    } else if (package_version == GRAPH_VERSION) {
        check_graph_entry(path, GRAPH_MAX_FRAMES + 1);
    } else {
        assert(package_version == 1 || package_version == 2);
        check_legacy_entry(path, clip_count);
    }
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--two-clip-entry-only") == 0) {
        int passed = check_video_entry(2, 0);
        free(trace);
        return !passed;
    }
    if (!check_video_entry(1, 0) || !check_video_entry(1, VIDEO_LOOP_SEAMLESS) ||
        !check_video_entry(2, 0) || !check_video_entry(2, VIDEO_LOOP_SEAMLESS)) {
        free(trace);
        return 1;
    }
    check_video_cycle(0);
    check_video_cycle(VIDEO_LOOP_SEAMLESS);
    check_long_and_limits();
    check_invalid();
    puts("v4: parser, CRC, decode, bounds, timing, multi-clip loops, 4300 frames");
    check_v1();
    check_v2(12);
    check_v2(18);
    check_v3();
    for (int i = 1; i < argc; i++)
        check_real_pack(argv[i]);
    free(trace);
    return 0;
}
