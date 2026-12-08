/* uartsniff: copy every UART4 byte into mod RAM, where the host can peek it.
 *
 * The radio already stores each received byte in bt_rxbuf -- but at bt_rxbuf[bt_rx_len], and
 * bt_rx_line_byte only advances bt_rx_len for lines that start '+', 'O' or 'E'. Anything else
 * overwrites itself in place, so a multi-line reply from the BHT board (or from the B707 behind
 * it, which the board passes through) is invisible from the host: asking the chip for its help
 * table returns "OK" and nothing else. This keeps the raw stream instead.
 *
 * Hook: UART4_IRQHandler's `bl bt_uart4_rx_byte`, which is reached for every byte on a radio that
 * has a BT board (bt_module_ok). Taking it there rather than inside bt_uart4_rx_byte matters --
 * that function drops bytes when bt_rx_hold is set, which is exactly when a reply is being
 * processed. Runs in the UART4 ISR: no OS calls, no floating point, just a RAM write.
 *
 * Read it with the host script in docs/aprs.md; the ring and its head are at the mod's RAM slice,
 * which tools/radio.py mods reports.
 */
#include "fw.h"

#define RING   1024u
#define MAGIC  0x31464E53u            /* "SNF1" */

struct sniff {
    uint32_t magic;
    volatile uint16_t head;           /* next write index */
    volatile uint16_t wraps;          /* ring wraps, so the host can tell it missed bytes */
    volatile uint32_t count;          /* bytes seen since init */
    volatile uint8_t ring[RING];
};

static struct sniff *S(void)
{
    return (struct sniff *)(void *)MOD_RAM;
}

/* UART4_IRQHandler -> bt_uart4_rx_byte. Record, then let the stock path run unchanged. */
void sniff_rx(void)
{
    struct sniff *s = S();
    if (s->magic != MAGIC) {          /* mod RAM is not zeroed at boot */
        s->magic = MAGIC;
        s->head = 0;
        s->wraps = 0;
        s->count = 0;
    }
    uint32_t h = s->head;
    s->ring[h] = uart4_rx_char;
    if (++h >= RING) {
        h = 0;
        s->wraps++;
    }
    s->head = (uint16_t)h;
    s->count++;
    bt_uart4_rx_byte();
}
