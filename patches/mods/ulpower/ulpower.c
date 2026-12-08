/* ulpower: an "ultra low" TX power mode -- a ceiling on the PA drive DAC.
 *
 * Tx Power is a per-channel 2-bit field (Chan Set 7, record +8 [3:2]) and all four values are
 * taken: Lo, Mi, Hi, Turbo. So a fifth level cannot live there. What every level does have in
 * common is apc_dac_write: the only writer of the PA power DAC, and the funnel all twelve of its
 * callers pass through -- rf_cmd_apply_lo, rf_cmd_apply_hi and rf_tx_aprs_afsk included, which is
 * what makes this cover the TNC's transmissions as well as ordinary PTT.
 *
 * Hook: apc_dac_write's `bl DAC_SetChannel1Data`, so this sees the value in DAC units after the
 * <<4 scaling the stock code applies, and can cap it. Capping, not scaling: a ceiling is
 * predictable, is monotonic in the stock setting, and cannot raise power on any path.
 *
 * `last` records what the radio asked for, which is the point of shipping this off by default:
 * the DAC value Lo corresponds to is not written down anywhere, so transmit once on Lo, read
 * `last`, and choose a cap from a number that came off the radio rather than a guess.
 */
#include "fw.h"

#define MAGIC 0x314C5055u                 /* "UPL1" */

struct ul {
    uint32_t magic;
    volatile uint8_t on;                  /* 0 = stock behaviour */
    uint8_t pad;
    volatile uint16_t cap;                /* DAC units (0..0xFFF0), the ceiling while on */
    volatile uint16_t last;               /* what the radio last asked for, before capping */
    volatile uint16_t applied;            /* what was actually written */
    volatile uint32_t capped;             /* times the ceiling actually bit */
};

static struct ul *U(void)
{
    return (struct ul *)(void *)MOD_RAM;
}

/* apc_dac_write -> DAC_SetChannel1Data(align, data). Stock args pass straight through. */
void ul_dac(uint32_t align, uint32_t data)
{
    struct ul *u = U();
    if (u->magic != MAGIC) {              /* mod RAM is not zeroed at boot */
        u->magic = MAGIC;
        u->on = 0;
        u->cap = 0;
        u->capped = 0;
    }
    u->last = (uint16_t)data;
    if (u->on && u->cap && data > (uint32_t)u->cap) {
        data = u->cap;
        u->capped++;
    }
    u->applied = (uint16_t)data;
    DAC_SetChannel1Data(align, data);
}
