/* GD32E230C8 SRAM. The host loads only the initialized code image. */
ENTRY(nor_flash_service)
MEMORY {
    CODE (rx) : ORIGIN = 0x20000000, LENGTH = 0x1000
}

__mailbox = 0x20001000;
__buffer = 0x20001100;
__buffer_end = 0x20001c00;
__stack_top = 0x20002000;

SECTIONS {
    .text : {
        KEEP(*(.text.service))
        *(.text .text.* .rodata .rodata.*)
    } > CODE
    .state (NOLOAD) : { *(.data .data.* .bss .bss.* COMMON) } > CODE
    /DISCARD/ : { *(.ARM.exidx* .ARM.extab* .comment) }
}

ASSERT((nor_flash_service & ~1) == ORIGIN(CODE), "RAM entry must be first")
ASSERT(SIZEOF(.state) == 0, "RAM service must not need C startup")
ASSERT(__mailbox == ORIGIN(CODE) + LENGTH(CODE), "mailbox must follow code region")
ASSERT(__buffer_end - __buffer == 2816 && __stack_top - __buffer_end == 1024,
       "incorrect NOR buffer or stack layout")
