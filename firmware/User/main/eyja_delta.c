#include "eyja_delta.h"
#include "main.h"

#include <stddef.h>

enum {
    WIDTH = 240,
    HEIGHT = 240,
    LEGACY_FPS = 30,
    TIMED_FPS = 40,
    BATCH_ROWS = 6,
    BATCH_COUNT = HEIGHT / BATCH_ROWS,
    BATCH_PIXELS = BATCH_ROWS * WIDTH,
    BITMAP_BYTES = BATCH_PIXELS / 8,
    PACKED_BYTES = BITMAP_BYTES + BATCH_PIXELS,
    STORED_BYTES = PACKED_BYTES + PACKED_BYTES / 255 + 16,
    BLOCK_TABLE_BYTES = BATCH_COUNT * 2,
    KEY_BYTES = WIDTH * HEIGHT,
    HEADER_BYTES = 64,
    PALETTE_ENTRIES = 256,
    LEGACY_CLIP_COUNT = 12,
    GRAPH_VERSION = 3,
    GRAPH_CLIP_COUNT = 2 * EYJA_DELTA_CLASS_COUNT,
    GRAPH_WALK = 1,
    GRAPH_FIRST_SPELL = 5,
    GRAPH_SPELL_COUNT = EYJA_DELTA_CLASS_COUNT - GRAPH_FIRST_SPELL,
    GRAPH_MAX_FRAMES = 1024,
    GRAPH_PERIOD_US = 1000000 / TIMED_FPS,
    MAX_CLIP_COUNT = 18,
    CLIP_BYTES = 16,
    FRAME_BYTES = 8,
    PALETTE_OFFSET = HEADER_BYTES,
    CLIP_OFFSET = PALETTE_OFFSET + 2 * PALETTE_ENTRIES
};

#define FLASH_CAPACITY UINT32_C(0x01000000)
#define FLASH_RX DMA_CH3
#define FLASH_TX DMA_CH4
#define FLASH_CS GPIO_PIN_12
#define FLASH_SPI_BYTE (*(volatile uint8_t *)(uintptr_t)&SPI_DATA(SPI1))
#define FLASH_DMA_ENABLE (SPI_CTL1_DMAREN | SPI_CTL1_DMATEN)
#define FLASH_DMA_DONE (DMA_FLAG_ADD(DMA_FLAG_FTF, FLASH_RX) | DMA_FLAG_ADD(DMA_FLAG_FTF, FLASH_TX))
#define FLASH_DMA_ERROR (DMA_FLAG_ADD(DMA_FLAG_ERR, FLASH_RX) | DMA_FLAG_ADD(DMA_FLAG_ERR, FLASH_TX))
#define FLASH_DMA_CLEAR (DMA_FLAG_ADD(DMA_FLAG_G, FLASH_RX) | DMA_FLAG_ADD(DMA_FLAG_G, FLASH_TX))
#define BATCH_LZ4_FLAG UINT16_C(0x8000)
#define KEY_FLAG UINT32_C(0x80000000)

typedef struct {
    uint32_t table;
    uint32_t frames;
    uint32_t duration_us;
} Clip;

typedef struct {
    uint32_t offset;
    uint32_t length_flags;
} Frame;

static uint8_t packed[2][STORED_BYTES];
static uint16_t lcd_rows[2][WIDTH];
static uint16_t palette[PALETTE_ENTRIES];
static uint8_t block_table[BLOCK_TABLE_BYTES];
static Clip clips[MAX_CLIP_COUNT];
static uint32_t clip_count;
static uint32_t package_size;
static uint32_t palette_count;
static uint32_t package_fps;
static uint32_t package_version;
static uint8_t flash_dummy = 0xFFU;
static uint8_t flash_pending;

volatile EyjaDeltaStats eyja_delta_stats;

_Static_assert(PACKED_BYTES == 1620 && BATCH_COUNT == 40, "Unexpected delta batch size");
_Static_assert(sizeof(packed) + sizeof(lcd_rows) + sizeof(palette) +
               sizeof(block_table) + sizeof(clips) <= 5120, "Delta buffers exceed RAM budget");

static uint32_t read_u32(const uint8_t *bytes)
{
    return (uint32_t)bytes[0] | (uint32_t)bytes[1] << 8 |
           (uint32_t)bytes[2] << 16 | (uint32_t)bytes[3] << 24;
}

static uint16_t block_entry(unsigned block)
{
    const uint8_t *bytes = &block_table[2U * block];
    return (uint16_t)(bytes[0] | (uint16_t)bytes[1] << 8);
}

static uint16_t block_size(unsigned block)
{
    uint16_t entry = block_entry(block);
    return package_version == GRAPH_VERSION ? entry & ~BATCH_LZ4_FLAG : entry;
}

/* Return the raw length, or zero on a truncated or out-of-bounds block. */
static unsigned lz4_length(unsigned length, const uint8_t **input, const uint8_t *end)
{
    if (length == 15U) {
        unsigned extra;
        do {
            if (*input == end)
                return PACKED_BYTES + 1U;
            extra = *(*input)++;
            length += extra;
        } while (extra == 255U && length <= PACKED_BYTES);
    }
    return length;
}

static unsigned unpack_batch(const uint8_t *input, unsigned length, uint8_t *output)
{
    const uint8_t *end = input + length;
    unsigned used = 0;

    while (input < end) {
        unsigned token = *input++;
        unsigned literals = lz4_length(token >> 4, &input, end);
        unsigned offset, match;
        if (literals > PACKED_BYTES - used || literals > (unsigned)(end - input))
            return 0;
        memcpy(output + used, input, literals);
        input += literals;
        used += literals;
        if (input == end)
            return used;

        if (end - input < 2)
            return 0;
        offset = input[0] | (unsigned)input[1] << 8;
        input += 2;
        match = lz4_length(token & 15U, &input, end) + 4U;
        if (offset == 0U || offset > used || match > PACKED_BYTES - used)
            return 0;
        if (offset >= match) {
            memcpy(output + used, output + used - offset, match);
            used += match;
        } else {
            /* LZ4 matches can repeat bytes emitted by this same match. */
            while (match-- != 0U) {
                output[used] = output[used - offset];
                used++;
            }
        }
    }
    return 0;
}

typedef struct {
    uint32_t base;
    uint32_t remainder;
    uint32_t divisor;
    uint32_t error;
} FramePeriod;

/* The supported 72/96/128 MHz clocks give 9/12/16 SysTick ticks per us. */
static int period_init(FramePeriod *period, const Clip *clip, uint32_t tick_hz,
                       uint32_t fps)
{
    uint32_t ticks_per_us = tick_hz / 1000000U;

    if (clip->frames < 2U || ticks_per_us == 0U || tick_hz % 1000000U != 0U)
        return 0;
    if (clip->duration_us != 0U) {
        uint32_t ticks;
        if (fps != TIMED_FPS || clip->duration_us > UINT32_MAX / ticks_per_us)
            return 0;
        ticks = clip->duration_us * ticks_per_us;
        period->divisor = clip->frames - 1U;
        period->base = ticks / period->divisor;
        period->remainder = ticks % period->divisor;
    } else {
        if (fps != LEGACY_FPS)
            return 0;
        /* Preserve the original v1 fixed-period schedule. */
        period->base = tick_hz / fps;
        period->remainder = 0U;
        period->divisor = 1U;
    }
    period->error = 0U;
    return period->base != 0U && period->base < SysTick_LOAD_RELOAD_Msk;
}

static uint32_t period_next(FramePeriod *period)
{
    uint32_t ticks = period->base;
    /* Subtraction avoids overflowing even when the divisor is large. */
    if (period->error >= period->divisor - period->remainder) {
        period->error -= period->divisor - period->remainder;
        ticks++;
    } else {
        period->error += period->remainder;
    }
    return ticks;
}

static void spi_prescale_4(uint32_t spi)
{
    spi_disable(spi);
    SPI_CTL0(spi) = (SPI_CTL0(spi) & ~SPI_CTL0_PSC) | SPI_PSC_4;
    spi_enable(spi);
}

static void flash_init(void)
{
    uint32_t control_pins = FLASH_CS | GPIO_PIN_10 | GPIO_PIN_11;

    rcu_periph_clock_enable(RCU_GPIOB);
    /* PB10/WP# and PB11/HOLD# must be inactive from a cold boot. */
    GPIO_BOP(GPIOB) = control_pins;
    gpio_output_options_set(GPIOB, GPIO_OTYPE_PP, GPIO_OSPEED_50MHZ, control_pins);
    gpio_mode_set(GPIOB, GPIO_MODE_OUTPUT, GPIO_PUPD_NONE, control_pins);
    Hardware_SPI1_Init();
    spi_prescale_4(SPI1);

    rcu_periph_clock_enable(RCU_DMA);
    dma_deinit(FLASH_RX);
    dma_deinit(FLASH_TX);
    DMA_CHPADDR(FLASH_RX) = (uint32_t)(uintptr_t)&SPI_DATA(SPI1);
    DMA_CHPADDR(FLASH_TX) = (uint32_t)(uintptr_t)&SPI_DATA(SPI1);
    DMA_CHMADDR(FLASH_TX) = (uint32_t)(uintptr_t)&flash_dummy;
    DMA_CHCTL(FLASH_RX) = DMA_CHXCTL_MNAGA | DMA_PRIORITY_ULTRA_HIGH;
    DMA_CHCTL(FLASH_TX) = DMA_CHXCTL_DIR | DMA_PRIORITY_HIGH;
}

static int flash_spi_ready(void)
{
    uint32_t limit = 65536U;
    do {
        if ((SPI_STAT(SPI1) & (SPI_STAT_TBE | SPI_STAT_TRANS)) == SPI_STAT_TBE)
            return 1;
    } while (--limit != 0U);
    return 0;
}

static int flash_exchange(uint8_t byte)
{
    uint32_t limit = 65536U;

    while ((SPI_STAT(SPI1) & SPI_STAT_TBE) == 0U) {
        if (--limit == 0U)
            return -1;
    }
    FLASH_SPI_BYTE = byte;
    limit = 65536U;
    while ((SPI_STAT(SPI1) & SPI_STAT_RBNE) == 0U) {
        if (--limit == 0U)
            return -1;
    }
    return FLASH_SPI_BYTE;
}

static int flash_read_id(uint32_t *id)
{
    unsigned i;
    int result = -1;

    *id = 0;
    GPIO_BC(GPIOB) = FLASH_CS;
    if (flash_exchange(0x9FU) >= 0) {
        for (i = 0; i < 3U; i++) {
            int byte = flash_exchange(0xFFU);
            if (byte < 0)
                break;
            *id = (*id << 8) | (uint32_t)byte;
        }
        if (i == 3U && flash_spi_ready())
            result = 0;
    }
    GPIO_BOP(GPIOB) = FLASH_CS;
    return result;
}

static int flash_start(uint32_t offset, void *destination, uint16_t length)
{
    uint32_t address = EYJA_DELTA_FLASH_BASE + offset;

    if (flash_pending != 0U || length == 0U ||
        offset > FLASH_CAPACITY - EYJA_DELTA_FLASH_BASE ||
        length > FLASH_CAPACITY - address)
        return -1;

    GPIO_BC(GPIOB) = FLASH_CS;
    if (flash_exchange(0x03U) < 0 ||
        flash_exchange((uint8_t)(address >> 16)) < 0 ||
        flash_exchange((uint8_t)(address >> 8)) < 0 ||
        flash_exchange((uint8_t)address) < 0) {
        GPIO_BOP(GPIOB) = FLASH_CS;
        return -1;
    }

    DMA_INTC = FLASH_DMA_CLEAR;
    DMA_CHMADDR(FLASH_RX) = (uint32_t)(uintptr_t)destination;
    DMA_CHCNT(FLASH_RX) = length;
    DMA_CHCNT(FLASH_TX) = length;
    __DMB();
    DMA_CHCTL(FLASH_RX) |= DMA_CHXCTL_CHEN;
    DMA_CHCTL(FLASH_TX) |= DMA_CHXCTL_CHEN;
    SPI_CTL1(SPI1) |= FLASH_DMA_ENABLE;
    flash_pending = 1;
    return 0;
}

static int flash_wait(void)
{
    uint32_t limit = 262144U;
    uint32_t flags;
    int drained;

    if (flash_pending == 0U)
        return 0;

    do {
        flags = DMA_INTF & (FLASH_DMA_DONE | FLASH_DMA_ERROR);
    } while (flags != FLASH_DMA_DONE && (flags & FLASH_DMA_ERROR) == 0U && --limit != 0U);

    SPI_CTL1(SPI1) &= ~FLASH_DMA_ENABLE;
    DMA_CHCTL(FLASH_RX) &= ~DMA_CHXCTL_CHEN;
    DMA_CHCTL(FLASH_TX) &= ~DMA_CHXCTL_CHEN;
    drained = flash_spi_ready();
    GPIO_BOP(GPIOB) = FLASH_CS;
    flash_pending = 0;
    __DMB();
    return flags == FLASH_DMA_DONE && drained ? 0 : -1;
}

static int flash_read(uint32_t offset, void *destination, uint16_t length)
{
    return flash_start(offset, destination, length) == 0 && flash_wait() == 0 ? 0 : -1;
}

static uint32_t directory_end(void)
{
    return CLIP_OFFSET + clip_count * CLIP_BYTES;
}

static int package_span(uint32_t offset, uint32_t length)
{
    return offset >= directory_end() && offset <= package_size &&
           length <= package_size - offset;
}

static EyjaDeltaStatus read_frame(unsigned action, uint32_t frame, Frame *record)
{
    uint8_t bytes[FRAME_BYTES];
    uint32_t size;

    if (action >= clip_count || frame >= clips[action].frames)
        return EYJA_DELTA_BAD_FRAME;
    if (flash_read(clips[action].table + frame * FRAME_BYTES, bytes, sizeof(bytes)) != 0)
        return EYJA_DELTA_FLASH_IO;
    record->offset = read_u32(bytes);
    record->length_flags = read_u32(bytes + 4);
    size = record->length_flags & ~KEY_FLAG;
    if (frame == 0U) {
        if (record->length_flags != (KEY_FLAG | KEY_BYTES))
            return EYJA_DELTA_BAD_FRAME;
    } else {
        if ((record->length_flags & KEY_FLAG) != 0U)
            return EYJA_DELTA_BAD_FRAME;
        if (size == 0U)
            return EYJA_DELTA_OK;
        if (size < BLOCK_TABLE_BYTES || size > BLOCK_TABLE_BYTES + BATCH_COUNT *
                   (package_version == GRAPH_VERSION ? STORED_BYTES : PACKED_BYTES))
            return EYJA_DELTA_BAD_FRAME;
    }
    return package_span(record->offset, size) ? EYJA_DELTA_OK : EYJA_DELTA_BAD_FRAME;
}

static EyjaDeltaStatus load_package(void)
{
    uint8_t bytes[HEADER_BYTES];
    uint32_t id;
    uint32_t count;
    uint32_t version, fps;
    uint32_t seen = 0;
    unsigned i;

    if (flash_read_id(&id) != 0)
        return EYJA_DELTA_FLASH_IO;
    eyja_delta_stats.flash_id = id;
    if (id != UINT32_C(0xC84018))
        return EYJA_DELTA_WRONG_FLASH;
    if (flash_read(0, bytes, sizeof(bytes)) != 0)
        return EYJA_DELTA_FLASH_IO;
    count = read_u32(bytes + 28);
    version = read_u32(bytes + 8);
    fps = read_u32(bytes + 20);
    if (memcmp(bytes, "EYJADLT1", 8) != 0 ||
        !((version == 1U && fps == LEGACY_FPS) ||
          ((version == 2U || version == GRAPH_VERSION) && fps == TIMED_FPS)) ||
        read_u32(bytes + 12) != WIDTH || read_u32(bytes + 16) != HEIGHT ||
        read_u32(bytes + 24) != BATCH_ROWS ||
        (version == GRAPH_VERSION ? count != GRAPH_CLIP_COUNT :
         (count != LEGACY_CLIP_COUNT && count != MAX_CLIP_COUNT)) ||
        read_u32(bytes + 36) != PALETTE_OFFSET || read_u32(bytes + 40) != CLIP_OFFSET ||
        (read_u32(bytes + 52) | read_u32(bytes + 56) | read_u32(bytes + 60)) != 0U)
        return EYJA_DELTA_BAD_PACKAGE;

    clip_count = count;
    package_fps = fps;
    package_version = version;
    palette_count = read_u32(bytes + 32);
    package_size = read_u32(bytes + 44);
    if (palette_count == 0U || palette_count > PALETTE_ENTRIES ||
        package_size < directory_end() || package_size > FLASH_CAPACITY - EYJA_DELTA_FLASH_BASE)
        return EYJA_DELTA_BAD_PACKAGE;
    eyja_delta_stats.package_bytes = package_size;
    /* The uploader verifies every written byte; boot checks headers and bounds. */
    eyja_delta_stats.payload_crc32 = read_u32(bytes + 48);

    /* The project's Cortex-M23 target is little endian, like the RGB565 palette. */
    if (flash_read(PALETTE_OFFSET, palette, sizeof(palette)) != 0)
        return EYJA_DELTA_FLASH_IO;
    for (i = 0; i < clip_count; i++) {
        uint32_t action, frames, table, duration_us;
        FramePeriod period;
        if (flash_read(CLIP_OFFSET + i * CLIP_BYTES, bytes, CLIP_BYTES) != 0)
            return EYJA_DELTA_FLASH_IO;
        action = read_u32(bytes);
        frames = read_u32(bytes + 4);
        table = read_u32(bytes + 8);
        duration_us = read_u32(bytes + 12);
        if (action >= clip_count || (seen & (1U << action)) != 0U)
            return EYJA_DELTA_BAD_PACKAGE;
        seen |= 1U << action;
        if (version == GRAPH_VERSION && frames == 0U) {
            unsigned action_class = action % EYJA_DELTA_CLASS_COUNT;
            if (table != 0U || duration_us != 0U || action_class <= GRAPH_WALK)
                return EYJA_DELTA_BAD_PACKAGE;
            continue;
        }
        if (frames < 2U || frames > package_size / FRAME_BYTES ||
            !package_span(table, frames * FRAME_BYTES) ||
            (version == 1U ? duration_us != 0U : duration_us == 0U) ||
            (version == GRAPH_VERSION &&
             (frames > GRAPH_MAX_FRAMES || duration_us != (frames - 1U) * GRAPH_PERIOD_US)))
            return EYJA_DELTA_BAD_PACKAGE;
        clips[action] = (Clip){table, frames, duration_us};
        if (!period_init(&period, &clips[action], SystemCoreClock / 8U, fps))
            return EYJA_DELTA_BAD_PACKAGE;
    }
    if (version != GRAPH_VERSION &&
        (clips[0].frames != 4U * fps + 1U ||
         (version == 2U && clips[0].duration_us != 4000000U)))
        return EYJA_DELTA_BAD_PACKAGE;

    for (i = 0; i < clip_count; i++) {
        Frame anchor;
        if (clips[i].frames == 0U)
            continue;
        EyjaDeltaStatus result = read_frame(i, 0, &anchor);
        if (result != EYJA_DELTA_OK)
            return result;
    }
    return EYJA_DELTA_OK;
}

static EyjaDeltaStatus key_batch(const uint8_t *indices, unsigned *slot)
{
    unsigned y, x;

    for (y = 0; y < BATCH_ROWS; y++) {
        uint16_t *line = lcd_rows[*slot];
        for (x = 0; x < WIDTH; x++) {
            uint8_t color = *indices++;
            if (color >= palette_count)
                return EYJA_DELTA_BAD_FRAME;
            line[x] = palette[color];
        }
        if (LCD_RunWait() == ERROR || LCD_RunQueue(line, WIDTH) == ERROR)
            return EYJA_DELTA_LCD_IO;
        *slot ^= 1U;
    }
    return EYJA_DELTA_OK;
}

static int changed_pixel(const uint8_t *bitmap, unsigned x)
{
    return (bitmap[x >> 3] & (1U << (x & 7U))) != 0U;
}

static EyjaDeltaStatus delta_batch(const uint8_t *packet, unsigned length,
                                   unsigned y0, unsigned *slot)
{
    const uint8_t *colors = packet + BITMAP_BYTES;
    const uint8_t *end = packet + length;
    unsigned y;

    for (y = 0; y < BATCH_ROWS; y++, packet += WIDTH / 8) {
        unsigned x = 0;
        while (x < WIDTH) {
            unsigned first;
            uint16_t *line;
            if ((x & 7U) == 0U && packet[x >> 3] == 0U) {
                x += 8;
                continue;
            }
            if (!changed_pixel(packet, x)) {
                x++;
                continue;
            }
            first = x;
            line = lcd_rows[*slot];
            do {
                uint8_t color;
                if (colors == end)
                    return EYJA_DELTA_BAD_FRAME;
                color = *colors++;
                if (color >= palette_count)
                    return EYJA_DELTA_BAD_FRAME;
                line[x - first] = palette[color];
                x++;
            } while (x < WIDTH && changed_pixel(packet, x));

            /* Compose into the other buffer before waiting for the previous window. */
            if (LCD_RunEnd() == ERROR ||
                LCD_RunStart((uint16_t)first, (uint16_t)(y0 + y),
                             (uint16_t)(x - 1U), (uint16_t)(y0 + y)) == ERROR ||
                LCD_RunQueue(line, (uint16_t)(x - first)) == ERROR)
                return EYJA_DELTA_LCD_IO;
            *slot ^= 1U;
        }
    }
    return colors == end ? EYJA_DELTA_OK : EYJA_DELTA_BAD_FRAME;
}

/* Find adjacent single-run rows with the same span, then stream one window. */
static EyjaDeltaStatus run_batch(const uint8_t *packet, unsigned length,
                                 unsigned y0, unsigned *slot)
{
    const uint8_t *rows[BATCH_ROWS];
    const uint8_t *end = packet + length;
    unsigned y;

    for (y = 0; y < BATCH_ROWS; y++) {
        unsigned runs;
        if (packet == end)
            return EYJA_DELTA_BAD_FRAME;
        rows[y] = packet;
        runs = *packet++;
        while (runs-- != 0U) {
            unsigned x, width;
            if (end - packet < 2)
                return EYJA_DELTA_BAD_FRAME;
            x = *packet++;
            width = *packet++;
            if (width == 0U || x + width > WIDTH || end - packet < (ptrdiff_t)width)
                return EYJA_DELTA_BAD_FRAME;
            packet += width;
        }
    }
    if (packet != end)
        return EYJA_DELTA_BAD_FRAME;

    for (y = 0; y < BATCH_ROWS;) {
        const uint8_t *run = rows[y];
        unsigned count = *run++;
        unsigned height = 1;

        if (count == 1U) {
            while (y + height < BATCH_ROWS) {
                const uint8_t *next = rows[y + height];
                if (next[0] != 1U || next[1] != run[0] || next[2] != run[1])
                    break;
                height++;
            }
        }

        while (count-- != 0U) {
            unsigned x = *run++, width = *run++;
            unsigned row = 0;
            do {
                uint16_t *pixels = lcd_rows[*slot];
                unsigned used = 0;
                unsigned first_row = row;
                do {
                    const uint8_t *colors = row == 0U ? run : rows[y + row] + 3U;
                    for (unsigned i = 0; i < width; i++) {
                        uint8_t color = colors[i];
                        if (color >= palette_count)
                            return EYJA_DELTA_BAD_FRAME;
                        pixels[used++] = palette[color];
                    }
                    row++;
                } while (row < height && used + width <= WIDTH);

                if (first_row == 0U &&
                    (LCD_RunEnd() == ERROR ||
                     LCD_RunStart((uint16_t)x, (uint16_t)(y0 + y),
                                  (uint16_t)(x + width - 1U),
                                  (uint16_t)(y0 + y + height - 1U)) == ERROR))
                    return EYJA_DELTA_LCD_IO;
                if (LCD_RunWait() == ERROR || LCD_RunQueue(pixels, (uint16_t)used) == ERROR)
                    return EYJA_DELTA_LCD_IO;
                *slot ^= 1U;
            } while (row < height);
            run += width;
        }
        y += height;
    }
    return EYJA_DELTA_OK;
}

static unsigned next_batch(unsigned batch, int key)
{
    if (!key) {
        while (batch < BATCH_COUNT && block_size(batch) == 0U)
            batch++;
    }
    return batch;
}

static EyjaDeltaStatus draw_frame(const Frame *frame)
{
    unsigned batch, next, packed_slot = 0, line_slot = 0;
    uint32_t position = frame->offset;
    uint16_t length;
    EyjaDeltaStatus result = EYJA_DELTA_OK;
    int key = (frame->length_flags & KEY_FLAG) != 0U;

    if (!key) {
        uint32_t total = BLOCK_TABLE_BYTES;
        if (frame->length_flags == 0U)
            return EYJA_DELTA_OK;
        if (flash_read(position, block_table, sizeof(block_table)) != 0)
            return EYJA_DELTA_FLASH_IO;
        for (batch = 0; batch < BATCH_COUNT; batch++) {
            unsigned size = block_size(batch);
            int compressed = package_version == GRAPH_VERSION &&
                             (block_entry(batch) & BATCH_LZ4_FLAG) != 0U;
            unsigned minimum = package_version == GRAPH_VERSION ? BATCH_ROWS : BITMAP_BYTES + 1U;
            if (compressed ? size == 0U || size > STORED_BYTES :
                size != 0U && (size < minimum || size > PACKED_BYTES))
                return EYJA_DELTA_BAD_FRAME;
            total += size;
        }
        if (total != frame->length_flags)
            return EYJA_DELTA_BAD_FRAME;
        position += BLOCK_TABLE_BYTES;
    }

    batch = next_batch(0, key);
    if (batch == BATCH_COUNT)
        return EYJA_DELTA_OK;
    if (LCD_RunPrepare() == ERROR)
        return EYJA_DELTA_LCD_IO;
    length = key ? BATCH_PIXELS : block_size(batch);
    if (flash_start(position, packed[0], length) != 0)
        return EYJA_DELTA_FLASH_IO;
    position += length;
    if (key && LCD_RunStart(0, 0, WIDTH - 1, HEIGHT - 1) == ERROR)
        result = EYJA_DELTA_LCD_IO;

    while (result == EYJA_DELTA_OK) {
        uint16_t next_length = 0;
        unsigned next_slot = packed_slot ^ 1U;
        const uint8_t *packet = packed[packed_slot];
        unsigned packet_length = length;
        if (flash_wait() != 0) {
            result = EYJA_DELTA_FLASH_IO;
            break;
        }
        if (!key && package_version == GRAPH_VERSION &&
            (block_entry(batch) & BATCH_LZ4_FLAG) != 0U) {
            packet_length = unpack_batch(packet, length, packed[next_slot]);
            if (packet_length < BATCH_ROWS) {
                result = EYJA_DELTA_BAD_FRAME;
                break;
            }
            packet = packed[next_slot];
            /* The compressed input is free for DMA while the output is drawn. */
            next_slot = packed_slot;
        }
        next = next_batch(batch + 1U, key);
        if (next < BATCH_COUNT) {
            next_length = key ? BATCH_PIXELS : block_size(next);
            if (flash_start(position, packed[next_slot], next_length) != 0) {
                result = EYJA_DELTA_FLASH_IO;
                break;
            }
            position += next_length;
        }

        if (key)
            result = key_batch(packed[packed_slot], &line_slot);
        else if (package_version == GRAPH_VERSION)
            result = run_batch(packet, packet_length, batch * BATCH_ROWS, &line_slot);
        else
            result = delta_batch(packed[packed_slot], length, batch * BATCH_ROWS, &line_slot);
        if (next == BATCH_COUNT)
            break;
        batch = next;
        length = next_length;
        packed_slot = next_slot;
    }
    if (flash_wait() != 0 && result == EYJA_DELTA_OK)
        result = EYJA_DELTA_FLASH_IO;
    if (LCD_RunEnd() == ERROR && result == EYJA_DELTA_OK)
        result = EYJA_DELTA_LCD_IO;
    return result;
}

typedef struct {
    uint32_t scheduled;
    uint32_t last_sample;
    uint32_t sample_ticks;
    uint32_t sample_frames;
    uint32_t tick_hz;
} FrameClock;

static uint32_t elapsed(uint32_t start, uint32_t now)
{
    return (start - now) & SysTick_LOAD_RELOAD_Msk;
}

static EyjaDeltaStatus play_clip(unsigned action, FrameClock *clock)
{
    uint32_t frame;
    unsigned action_class = action % EYJA_DELTA_CLASS_COUNT;
    int graph = package_version == GRAPH_VERSION;
    FramePeriod periods;
    uint32_t ticks_per_us = clock->tick_hz / 1000000U;

    if (action >= clip_count ||
        !period_init(&periods, &clips[action], clock->tick_hz, package_fps))
        return EYJA_DELTA_BAD_PACKAGE;

    /* The preceding clip has already drawn this clip's canonical frame 0. */
    for (frame = 1; frame < clips[action].frames; frame++) {
        uint32_t period = period_next(&periods);
        Frame entry;
        uint32_t start = SysTick->VAL;
        uint32_t now, duration, drawn_time;
        EyjaDeltaStatus result;

        eyja_delta_stats.clip = action;
        eyja_delta_stats.frame = frame;
        result = read_frame(action, frame, &entry);
        if (result == EYJA_DELTA_OK)
            result = draw_frame(&entry);
        if (result != EYJA_DELTA_OK)
            return result;

        now = SysTick->VAL;
        drawn_time = elapsed(start, now) / ticks_per_us;
        eyja_delta_stats.frame_us = drawn_time;
        eyja_delta_stats.frames++;
        if (graph) {
            eyja_delta_stats.class_frames[action_class]++;
            if (drawn_time > eyja_delta_stats.class_peak_frame_us[action_class])
                eyja_delta_stats.class_peak_frame_us[action_class] = drawn_time;
        }
        if (drawn_time > eyja_delta_stats.peak_frame_us)
            eyja_delta_stats.peak_frame_us = drawn_time;

        duration = elapsed(clock->scheduled, now);
        if (duration > period) {
            eyja_delta_stats.deadline_misses++;
            if (graph)
                eyja_delta_stats.class_deadline_misses[action_class]++;
            /* A missed deadline never skips a delta the next frame depends on. */
            clock->scheduled = now;
        } else {
            while (duration < period) {
                now = SysTick->VAL;
                duration = elapsed(clock->scheduled, now);
            }
            clock->scheduled = (clock->scheduled - period) & SysTick_LOAD_RELOAD_Msk;
        }

        clock->sample_frames++;
        clock->sample_ticks += elapsed(clock->last_sample, now);
        clock->last_sample = now;
        if (clock->sample_ticks >= clock->tick_hz) {
            uint32_t ms = clock->sample_ticks / (clock->tick_hz / 1000U);
            eyja_delta_stats.fps_x100 = (clock->sample_frames * 100000U + ms / 2U) / ms;
            clock->sample_ticks = 0;
            clock->sample_frames = 0;
        }
    }
    return EYJA_DELTA_OK;
}

static void show_error(EyjaDeltaStatus status)
{
    unsigned x, y;

    eyja_delta_stats.status = (uint32_t)status;
    eyja_delta_stats.errors++;
    TFT_LCD_LED(1);
    for (x = 0; x < WIDTH; x++) {
        unsigned stripe = x / 16U;
        lcd_rows[0][x] = stripe < (unsigned)status * 2U && (stripe & 1U) == 0U
                        ? UINT16_C(0xF800) : UINT16_C(0x1082);
    }
    if (LCD_RunPrepare() == SUCCESS && LCD_RunStart(0, 0, WIDTH - 1, 23) == SUCCESS) {
        for (y = 0; y < 24U; y++) {
            if (LCD_RunWait() == ERROR || LCD_RunQueue(lcd_rows[0], WIDTH) == ERROR)
                break;
        }
        (void)LCD_RunEnd();
    }
}

static uint32_t random_word(uint32_t *state)
{
    uint32_t value = *state;
    value ^= value << 13;
    value ^= value >> 17;
    value ^= value << 5;
    *state = value;
    return value;
}

static unsigned next_action(uint32_t *state, unsigned previous)
{
    unsigned action = 1U + random_word(state) % (clip_count - 2U);
    if (action >= previous)
        action++;
    return action;
}

/* Mix IRC40K phase and jitter against the CPU-derived SysTick. */
static uint32_t graph_seed(void)
{
    uint32_t seed = SysTick->VAL ^ UINT32_C(0xE14AF411);
    uint32_t samples = 0;
    uint32_t source = RCU_BDCTL & RCU_BDCTL_RTCSRC;

    if (source == RCU_RTCSRC_NONE || source == RCU_RTCSRC_IRC40K) {
        rcu_osci_on(RCU_IRC40K);
        if (rcu_osci_stab_wait(RCU_IRC40K) == SUCCESS) {
            rcu_periph_clock_enable(RCU_PMU);
            pmu_backup_write_enable();
            if (source == RCU_RTCSRC_NONE)
                rcu_rtc_clock_config(RCU_RTCSRC_IRC40K);
            rcu_periph_clock_enable(RCU_RTC);

            RTC_WPK = RTC_UNLOCK_KEY1;
            RTC_WPK = RTC_UNLOCK_KEY2;
            if (rtc_init_mode_enter() == SUCCESS) {
                uint32_t start, previous;
                /* An asynchronous divisor of one exposes each IRC40K tick. */
                RTC_PSC = PSC_FACTOR_S(32767U);
                RTC_CTL |= RTC_CTL_BPSHAD;
                rtc_init_mode_exit();
                start = SysTick->VAL;
                previous = RTC_SS;
                while (samples < 128U &&
                       elapsed(start, SysTick->VAL) < SystemCoreClock / 400U) {
                    uint32_t counter = RTC_SS;
                    if (counter == previous)
                        continue;
                    seed += SysTick->VAL ^ counter;
                    seed *= UINT32_C(0x9E3779B1);
                    seed ^= seed >> 16;
                    samples++;
                    previous = counter;
                }
            } else {
                rtc_init_mode_exit();
            }
            RTC_WPK = RTC_LOCK_KEY;
            rcu_periph_clock_disable(RCU_RTC);
            pmu_backup_write_disable();
        }
    }

    seed ^= SysTick->VAL;
    seed *= UINT32_C(0x85EBCA6B);
    seed ^= seed >> 13;
    eyja_delta_stats.seed_samples = samples;
    return seed != 0U ? seed : UINT32_C(0xE14AF411);
}

#ifdef PRIESTESS_PATROL
static unsigned priestess_egg_delay(uint32_t *random)
{
    return 120U * TIMED_FPS + random_word(random) % (120U * TIMED_FPS + 1U);
}

static EyjaDeltaStatus play_graph(FrameClock *clock, uint32_t *random)
{
    /* Look (either node), terminal, nod, sit and nap. */
    uint8_t bag[] = {2, 3, 4, 11, 12};
    unsigned remaining = 0, previous = 0;
    unsigned roam = 1, node = 0, cooldown = priestess_egg_delay(random);
    for (;;) {
        unsigned base = node * EYJA_DELTA_CLASS_COUNT, action;
        if (cooldown == 0U) {
            action = node ? base + GRAPH_WALK : GRAPH_FIRST_SPELL;
        } else if (roam) {
            action = base + (random_word(random) % 3U ? GRAPH_WALK : 0U);
            roam--;
        } else {
            if (!remaining) {
                remaining = sizeof(bag);
                for (unsigned i = remaining - 1; i > 0; i--) {
                    unsigned j = random_word(random) % (i + 1);
                    uint8_t swap = bag[i]; bag[i] = bag[j]; bag[j] = swap;
                }
                if (bag[remaining-1] == previous) {
                    bag[remaining-1] = bag[0];
                    bag[0] = (uint8_t)previous;
                }
            }
            unsigned choice = bag[remaining-1];
            action = choice == 2U ? base + 2U : choice;
            if (action / EYJA_DELTA_CLASS_COUNT != node) {
                action = base + GRAPH_WALK;
            } else {
                remaining--;
                previous = choice;
                roam = 1U + random_word(random) % 2U;
            }
        }
        unsigned count = eyja_delta_stats.sequence_count;
        eyja_delta_stats.sequence[count % EYJA_DELTA_SEQUENCE_LENGTH] = action;
        eyja_delta_stats.sequence_count = count + 1U;
        EyjaDeltaStatus result = play_clip(action, clock);
        if (result != EYJA_DELTA_OK)
            return result;
        if (action % EYJA_DELTA_CLASS_COUNT == GRAPH_WALK)
            node ^= 1U;
        unsigned played = clips[action].frames - 1U;
        cooldown = action == GRAPH_FIRST_SPELL ? priestess_egg_delay(random) :
                   (played < cooldown ? cooldown - played : 0U);
    }
}
#else
static unsigned roam_class(const Clip *node_clips, uint32_t *random)
{
    /* Transfer an absent optional action's weight to idle. */
    unsigned roll = random_word(random) % 100U;
    unsigned action_class;
    if (roll < 48U)
        return GRAPH_WALK;
    if (roll < 78U)
        return 0U;
    action_class = roll < 88U ? 2U : roll < 96U ? 3U : 4U;
    return node_clips[action_class].frames != 0U ? action_class : 0U;
}

static unsigned pick_spell(unsigned count, unsigned previous, uint32_t *random)
{
    if (count <= 1U)
        return 0U;
    unsigned choice = random_word(random) % (previous < count ? count - 1U : count);
    return choice + (choice >= previous);
}

static EyjaDeltaStatus play_graph(FrameClock *clock, uint32_t *random)
{
    uint8_t spells[GRAPH_SPELL_COUNT];
    unsigned spell_count = 0;
    unsigned node = 0;
    unsigned next_spell;
    unsigned cooldown = 4U * TIMED_FPS + random_word(random) % (3U * TIMED_FPS + 1U);
    int first = 1;

    /* Pick from distinct classes globally, independent of how many nodes have the clip. */
    for (unsigned action = GRAPH_FIRST_SPELL; action < EYJA_DELTA_CLASS_COUNT; action++) {
        if (clips[action].frames != 0U || clips[EYJA_DELTA_CLASS_COUNT + action].frames != 0U)
            spells[spell_count++] = (uint8_t)action;
    }
    next_spell = pick_spell(spell_count, spell_count, random);

    for (;;) {
        uint32_t count = eyja_delta_stats.sequence_count;
        unsigned base = node * EYJA_DELTA_CLASS_COUNT;
        unsigned action_class, action;
        EyjaDeltaStatus result;

        if (first) {
            action_class = random_word(random) & 1U;
            first = 0;
        } else if (spell_count != 0U && cooldown == 0U) {
            action_class = spells[next_spell];
            /* Keep the same choice through the walk. The other node has this spell. */
            if (clips[base + action_class].frames == 0U)
                action_class = GRAPH_WALK;
        } else {
            action_class = roam_class(&clips[base], random);
        }

        action = base + action_class;
        eyja_delta_stats.sequence[count % EYJA_DELTA_SEQUENCE_LENGTH] = action;
        eyja_delta_stats.sequence_count = count + 1U;
        result = play_clip(action, clock);
        if (result != EYJA_DELTA_OK)
            return result;
        if (action_class == GRAPH_WALK)
            node ^= 1U;
        if (action_class >= GRAPH_FIRST_SPELL) {
            /* Start counting when the cast clip has returned to its anchor. */
            cooldown = 14U * TIMED_FPS + random_word(random) % (10U * TIMED_FPS + 1U);
            next_spell = pick_spell(spell_count, next_spell, random);
        } else {
            unsigned played = clips[action].frames - 1U;
            cooldown = played < cooldown ? cooldown - played : 0U;
        }
    }
}

#endif

static const uint8_t intro[] = {6, 7, 8, 9, 10, 11, 1, 2, 4, 3, 5, 12, 13, 14, 15, 16, 17};

_Static_assert(sizeof(intro) == MAX_CLIP_COUNT - 1U, "Intro must cover all non-idle clips");

void EyjaDelta_Run(void)
{
    FrameClock clock = {0};
    Frame anchor;
    EyjaDeltaStatus result;
    uint32_t random = UINT32_C(0xE14AF411);

    RCU_Init();
    SystemCoreClockUpdate();
    systick_config();
    Hardware_SPI0_Init();
    spi_prescale_4(SPI0);
    TFT_LCD_Init();
    TFT_LCD_LED(0);
    flash_init();

    result = load_package();
    if (result == EYJA_DELTA_OK)
        result = read_frame(0, 0, &anchor);
    if (result == EYJA_DELTA_OK)
        result = draw_frame(&anchor);
    if (result == EYJA_DELTA_OK) {
        TFT_LCD_LED(1);
        SysTick->CTRL = 0;
        SysTick->LOAD = SysTick_LOAD_RELOAD_Msk;
        SysTick->VAL = 0;
        SysTick->CTRL = SysTick_CTRL_ENABLE_Msk;
        clock.tick_hz = SystemCoreClock / 8U;
        if (package_version == GRAPH_VERSION)
            random = graph_seed();
        eyja_delta_stats.startup_seed = random;
        clock.scheduled = clock.last_sample = SysTick->VAL;

        if (package_version == GRAPH_VERSION) {
            result = play_graph(&clock, &random);
        } else {
            unsigned intro_count = clip_count - 1U;
            unsigned i, previous;

            for (i = 0; i < intro_count && result == EYJA_DELTA_OK; i++)
                result = play_clip(intro[i], &clock);
            previous = intro[intro_count - 1U];
            while (result == EYJA_DELTA_OK) {
                unsigned count = 1U + (random_word(&random) & 1U);
                unsigned action = next_action(&random, previous);
                for (i = 0; i < count && result == EYJA_DELTA_OK; i++)
                    result = play_clip(0, &clock);
                if (result == EYJA_DELTA_OK)
                    result = play_clip(action, &clock);
                previous = action;
            }
        }
    }
    show_error(result);
    for (;;) {
        __WFI();
    }
}
