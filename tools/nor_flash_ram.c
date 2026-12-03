/* GD32E230 SPI1 single-I/O NOR service. No C runtime or MCU flash writes. */
#include <stdint.h>

#define REG32(addr) (*(volatile uint32_t *)(addr))
#define BIT(n) (1U << (n))
#define RCU_CFG0 REG32(0x40021004U)
#define RCU_APB1RST REG32(0x40021010U)
#define RCU_AHBEN REG32(0x40021014U)
#define RCU_APB1EN REG32(0x4002101cU)
#define GPIO_CTL REG32(0x48000400U)
#define GPIO_OMODE REG32(0x48000404U)
#define GPIO_OSPD REG32(0x48000408U)
#define GPIO_PUD REG32(0x4800040cU)
#define GPIO_BOP REG32(0x48000418U)
#define GPIO_AFSEL1 REG32(0x48000424U)
#define SPI_CTL0 REG32(0x40003800U)
#define SPI_CTL1 REG32(0x40003804U)
#define SPI_STAT REG32(0x40003808U)
#define SPI_DATA (*(volatile uint8_t *)0x4000380cU)
#define SYST_CSR REG32(0xe000e010U)
#define SYST_RVR REG32(0xe000e014U)
#define SYST_CVR REG32(0xe000e018U)
#define SYST_MASK 0xffffffU

#define CS BIT(12)
#define TBE BIT(1)
#define RBNE BIT(0)
#define TRANS BIT(7)
#define WIP BIT(0)
#define WEL BIT(1)
#define CAPACITY 0x1000000U
#define SECTOR 4096U
#define PAGE 256U
#define BUFFER_SIZE 2816U
#define MAGIC 0x31524f4eU /* NOR1 */
#define CAP_PROGRAM_CHUNK BIT(0)
#define CAP_SECTOR_CRC32 BIT(1)

enum { INFO = 1, READ, ERASE_SECTOR, PROGRAM_PAGE, PROGRAM_CHUNK, SECTOR_CRC32 };
enum { OK, ERR_SPI, ERR_RANGE, ERR_WRITE_DISABLED, ERR_BUSY, ERR_WEL, ERR_CLOCK, ERR_COMMAND };

/* Keep in sync with the Python mailbox layout. Publish magic/response last. */
struct mailbox {
    uint32_t magic, request, response, command, address, length;
    uint32_t result, value, write_start, write_length;
};
_Static_assert(sizeof(struct mailbox) == 10U * sizeof(uint32_t), "unexpected mailbox layout");
extern volatile struct mailbox __mailbox;
extern uint8_t __buffer[BUFFER_SIZE];

static void barrier(void)
{
    __asm volatile ("dmb" ::: "memory");
}

static int spi_wait(uint32_t mask, uint32_t expected)
{
    for (unsigned i = 0; i < 20000U; ++i) {
        if ((SPI_STAT & mask) == expected)
            return 1;
    }
    return 0;
}

static int spi_exchange(uint8_t tx)
{
    if (!spi_wait(TBE, TBE))
        return -1;
    SPI_DATA = tx;
    if (!spi_wait(RBNE, RBNE))
        return -1;
    return SPI_DATA;
}

/* Header addresses are three bytes, MSB first. A negative address omits them. */
static unsigned transaction(uint8_t opcode, int address, uint8_t *data,
                            unsigned length, int send)
{
    GPIO_BOP = CS << 16;
    int byte = spi_exchange(opcode);
    if (byte >= 0 && address >= 0) {
        for (int shift = 16; shift >= 0 && byte >= 0; shift -= 8)
            byte = spi_exchange((uint8_t)((unsigned)address >> shift));
    }
    for (unsigned i = 0; i < length && byte >= 0; ++i) {
        byte = spi_exchange(send ? data[i] : 0xffU);
        if (!send && byte >= 0)
            data[i] = (uint8_t)byte;
    }
    int idle = spi_wait(TBE | TRANS, TBE);
    GPIO_BOP = CS;
    return byte < 0 || !idle ? ERR_SPI : OK;
}

static unsigned wait_ready(uint8_t *status)
{
    uint32_t start = SYST_CVR;
    do {
        unsigned result = transaction(0x05, -1, status, 1, 0);
        if (result != OK || (*status & WIP) == 0)
            return result;
    } while (((start - SYST_CVR) & SYST_MASK) < 13500000U); /* 1.5 s at HCLK/8 */
    return ERR_BUSY;
}

static unsigned write_nor(uint8_t opcode, uint32_t address, uint8_t *data, unsigned length)
{
    uint8_t status;
    unsigned result = wait_ready(&status);
    if (result != OK)
        return result;
    result = transaction(0x06, -1, 0, 0, 0); /* Write Enable latch only */
    if (result == OK)
        result = transaction(0x05, -1, &status, 1, 0);
    if (result == OK && (status & WEL) == 0)
        result = ERR_WEL;
    if (result == OK)
        result = transaction(opcode, (int)address, data, length, 1);
    if (result == OK)
        result = wait_ready(&status);
    if (result == OK && (status & WEL) != 0)
        result = ERR_WEL;
    if (result != OK)
        (void)transaction(0x04, -1, 0, 0, 0); /* Best-effort latch cleanup */
    return result;
}

static unsigned program_chunk(uint32_t addr, uint32_t len)
{
    uint8_t *data = __buffer;
    while (len != 0U) {
        unsigned count = PAGE - (addr & (PAGE - 1U));
        if (count > len)
            count = len;
        unsigned i = 0;
        while (i < count && data[i] == 0xffU)
            ++i;
        if (i < count) {
            __mailbox.value = addr;
            unsigned result = write_nor(0x02, addr, data, count);
            if (result != OK)
                return result;
        }
        addr += count;
        data += count;
        len -= count;
    }
    return OK;
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, unsigned length)
{
    for (unsigned i = 0; i < length; ++i) {
        crc ^= data[i];
        for (unsigned bit = 0; bit < 8; ++bit)
            crc = (crc >> 1) ^ (0xedb88320U & (0U - (crc & 1U)));
    }
    return crc;
}

static unsigned sector_crc32(uint32_t address)
{
    uint32_t crc = UINT32_MAX;
    for (unsigned offset = 0; offset < SECTOR;) {
        unsigned length = SECTOR - offset;
        if (length > BUFFER_SIZE)
            length = BUFFER_SIZE;
        unsigned result = transaction(0x03, (int)(address + offset), __buffer, length, 0);
        if (result != OK)
            return result;
        crc = crc32_update(crc, __buffer, length);
        offset += length;
    }
    __mailbox.value = crc ^ UINT32_MAX;
    return OK;
}

static unsigned run_command(unsigned command, uint32_t addr, uint32_t len,
                            uint32_t write_start, uint32_t write_length)
{
    if (command == INFO) {
        unsigned result = transaction(0x9f, -1, __buffer, 3, 0);
        if (result == OK) {
            __mailbox.value = ((uint32_t)__buffer[0] << 16) |
                              ((uint32_t)__buffer[1] << 8) | __buffer[2];
            result = transaction(0x05, -1, __buffer, 1, 0);
        }
        if (result == OK)
            result = transaction(0x35, -1, __buffer + 1, 1, 0);
        if (result == OK)
            result = transaction(0x15, -1, __buffer + 2, 1, 0);
        return result;
    }
    if (command == PROGRAM_CHUNK)
        __mailbox.value = addr; /* On failure report the first page that did not finish. */
    if (command != READ && command != ERASE_SECTOR &&
        command != PROGRAM_PAGE && command != PROGRAM_CHUNK && command != SECTOR_CRC32)
        return ERR_COMMAND;
    if (addr >= CAPACITY || len == 0 || len > CAPACITY - addr)
        return ERR_RANGE;
    if (command == READ) {
        if (len > BUFFER_SIZE)
            return ERR_RANGE;
        return transaction(0x03, (int)addr, __buffer, len, 0);
    }
    if (command == SECTOR_CRC32) {
        if (len != SECTOR || (addr & (SECTOR - 1U)) != 0)
            return ERR_RANGE;
        return sector_crc32(addr);
    }
    if (write_length == 0 || addr < write_start || len > write_length ||
        addr - write_start > write_length - len)
        return ERR_WRITE_DISABLED;
    if (command == ERASE_SECTOR) {
        if (len != SECTOR || (addr & (SECTOR - 1U)) != 0)
            return ERR_RANGE;
        return write_nor(0x20, addr, 0, 0);
    }
    if (command == PROGRAM_CHUNK) {
        if (len > BUFFER_SIZE)
            return ERR_RANGE;
        return program_chunk(addr, len);
    }
    if (len > PAGE - (addr & (PAGE - 1U)))
        return ERR_RANGE;
    return write_nor(0x02, addr, __buffer, len);
}

static unsigned spi_init(void)
{
    /* PLL = IRC8M/2 * 18, PLL/AHB/APB1 divide by 1. Keep the live clock tree. */
    if ((RCU_CFG0 & 0x883d07fcU) != 0x08040008U)
        return ERR_CLOCK;

    RCU_AHBEN |= BIT(18);  /* GPIOB */
    RCU_APB1EN |= BIT(14); /* SPI1 */
    (void)RCU_AHBEN;
    (void)RCU_APB1EN;
    GPIO_BOP = BIT(10) | BIT(11) | CS;
    GPIO_OMODE &= ~(0x3fU << 10);
    GPIO_OSPD |= 0xfffU << 20;
    GPIO_PUD = (GPIO_PUD & ~(0xfffU << 20)) | (2U << 28); /* MISO pull-down */
    GPIO_AFSEL1 &= 0x000fffffU; /* PB13/PB14/PB15: AF0 */

    RCU_APB1RST |= BIT(14);
    RCU_APB1RST &= ~BIT(14);
    SPI_CTL1 = (7U << 8) | BIT(12); /* 8-bit frames and FIFO accesses */
    SPI_CTL0 = BIT(2) | (3U << 3) | BIT(8) | BIT(9) | BIT(6); /* Mode 0, /16 */
    /* PB10..12 output, PB13..15 alternate function. */
    GPIO_CTL = (GPIO_CTL & ~(0xfffU << 20)) | (0xa95U << 20);

    SYST_CSR = 0;
    SYST_RVR = SYST_MASK;
    SYST_CVR = 0;
    SYST_CSR = 1; /* HCLK/8, no exception */
    return OK;
}

__attribute__((section(".text.service"), noreturn))
void nor_flash_service(void)
{
    const uint32_t write_start = __mailbox.write_start;
    uint32_t write_length = __mailbox.write_length;
    if (write_start >= CAPACITY || write_length >= CAPACITY ||
        write_length > CAPACITY - write_start || ((write_start | write_length) & (SECTOR - 1U)))
        write_length = 0;

    const unsigned init_result = spi_init();
    __mailbox.result = init_result;
    /* Before the first command, the existing response value carries capabilities. */
    __mailbox.value = CAP_PROGRAM_CHUNK | CAP_SECTOR_CRC32;
    barrier();
    __mailbox.magic = MAGIC;
    uint32_t completed = 0;
    for (;;) {
        const uint32_t request = __mailbox.request;
        if (request == completed)
            continue;
        barrier();
        __mailbox.result = init_result != OK ? init_result :
            run_command(__mailbox.command, __mailbox.address, __mailbox.length,
                        write_start, write_length);
        completed = request;
        barrier();
        __mailbox.response = completed;
    }
}
