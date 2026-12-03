#ifndef EYJA_DELTA_H
#define EYJA_DELTA_H

#include <stdint.h>

#define EYJA_DELTA_FLASH_BASE UINT32_C(0x00010000)

typedef enum {
    EYJA_DELTA_OK,
    EYJA_DELTA_FLASH_IO,
    EYJA_DELTA_WRONG_FLASH,
    EYJA_DELTA_BAD_PACKAGE,
    EYJA_DELTA_BAD_FRAME,
    EYJA_DELTA_LCD_IO
} EyjaDeltaStatus;

#define EYJA_DELTA_CLASS_COUNT 8U
#define EYJA_DELTA_SEQUENCE_LENGTH 32U

typedef struct {
    uint32_t frame_us;
    uint32_t peak_frame_us;
    uint32_t fps_x100;
    uint32_t deadline_misses;
    uint32_t errors;
    uint32_t clip;
    uint32_t frame;
    uint32_t status;
    uint32_t flash_id;
    uint32_t package_bytes;
    uint32_t payload_crc32;
    uint32_t frames;              /* Completed timed frames, including holds. */
    uint32_t startup_seed;
    uint32_t seed_samples;       /* IRC40K edges sampled at boot. */
    uint32_t sequence_count;     /* Graph clips started since boot. */
    uint32_t sequence[EYJA_DELTA_SEQUENCE_LENGTH]; /* Clip ID ring, oldest at count % length when full. */
    uint32_t class_frames[EYJA_DELTA_CLASS_COUNT];
    uint32_t class_deadline_misses[EYJA_DELTA_CLASS_COUNT];
    uint32_t class_peak_frame_us[EYJA_DELTA_CLASS_COUNT];
} EyjaDeltaStats;

extern volatile EyjaDeltaStats eyja_delta_stats;
/* Play a v1, v2 or v3 EYJADLT1 package from external flash. */
void EyjaDelta_Run(void);

#endif
