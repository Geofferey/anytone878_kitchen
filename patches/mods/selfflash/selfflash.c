/* selfflash: the buttonless flasher (patches/selfflash/flasher.c) carried in flash, so the host no longer
 * has to poke 1.5 KB of it into free mod RAM while the app runs.
 *
 * tools/selfflash.py `call`s sf_loader (the first code of this mod) over the debug channel. It never
 * returns: interrupts off, every DMA channel stopped (nothing may write RAM from here on), the flasher
 * blob copied to FLASHER_BASE in app RAM that is dead from this point, then a jump to its entry, which
 * sets its own stack and polls USB. It has to run from RAM: it rewrites the whole app area, this mod
 * included. The blob is linked for FLASHER_BASE by mod.py prebuild (tools/selfflash.py build). */
#include <stdint.h>
#include "flasher_blob.h"                   /* FLASHER_BLOB[], FLASHER_WORDS, FLASHER_BASE, FLASHER_ENTRY */

#define REG(a) (*(volatile uint32_t *)(a))

__attribute__((noreturn)) void sf_loader(void)
{
    __asm volatile("cpsid i" ::: "memory");
    for (uint32_t i = 0; i < 7; i++)        /* DMA1 ch1-7 CCR, DMA2 ch1-5 CCR: same as flasher_main */
        REG(0x40020008u + 20u * i) = 0;
    for (uint32_t i = 0; i < 5; i++)
        REG(0x40020408u + 20u * i) = 0;
    volatile uint32_t *dst = (volatile uint32_t *)FLASHER_BASE;
    for (uint32_t i = 0; i < FLASHER_WORDS; i++)
        dst[i] = FLASHER_BLOB[i];
    __asm volatile("dsb\n isb" ::: "memory");
    ((void (*)(void))FLASHER_ENTRY)();      /* flasher_entry: own SP, never returns */
    for (;;)
        ;
}
