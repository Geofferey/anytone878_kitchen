/* RAM-resident flasher for tools/selfflash.py: rewrites the application flash over the app's own USB
 * connection, without the bootloader and without any firmware change.
 *
 * Carried in flash by the selfflash mod (patches/mods/selfflash, linked at 0x20003000 by its prebuild):
 * the host `call`s the mod's loader from the PC-link task, which stops IRQs and DMA, copies this blob to
 * 0x20003000 and jumps to flasher_entry. It never returns: interrupts off, DMA stopped, own stack in the (now dead)
 * app RAM, then it polls the USB device peripheral directly, reusing the app's enumeration and
 * endpoint setup (bulk OUT EP3 = EP3R, bulk IN EP1 = EP1R, buffer table in PMA; the host checks the
 * layout before starting). Nothing here executes from flash, so any app page can be erased.
 *
 * Protocol: host command = exactly 12 bytes "SF" op 0 addr32 arg32 (LE); every reply is 12 bytes
 * "SF" op status addr32 val32.
 *   P            ping                       -> P 0 entry VERSION
 *   C addr       CRC32 of the 4 KB at addr   -> C 0 addr crc        (any 4 KB-aligned flash block)
 *   B addr crc   begin block                 -> B 0 addr 0 (send 4096 data bytes next) | B 2 (refused)
 *   (4096 bytes)                             -> D st addr val: st 0 written + verified,
 *                                               1 data CRC mismatch (nothing written), 3 flash error
 *                                               (val = FMC error bits | 0x100 timeout | 0x200 verify |
 *                                               0x400 not erased)
 *   X            reset (SYSRESETREQ) after the reply has been collected
 * Anything else (e.g. a debug-channel packet) -> "?" 0xFF 0 len.
 *
 * Writes are confined to 4 KB blocks in [FL_LO, FL_HI): never the bootloader below 0x08004000, never
 * the app-managed area at 0x080F5800 (whose 4 KB block starts at 0x080F5000). A block is erased as
 * two 2 KB pages, so it is correct for 2 KB (bank0) and 4 KB (bank1) page sizes alike.
 */
#include <stdint.h>

typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t u8;

#define VERSION   1u
#define REG(a)    (*(volatile u32 *)(a))
#define H16(a)    (*(volatile u16 *)(a))
#define USB_EPR(n) REG(0x40005C00u + 4u * (n))
#define USB_BTABLE (REG(0x40005C50u) & 0xFFF8u)
#define PMA(off)  H16(0x40006000u + 2u * (off))   /* PMA byte offset (even) -> 16-bit word, 32-bit stride */
#define EP_OUT    3u
#define EP_IN     1u
#define BLOCK     4096u
#define BUF       ((u8 *)0x20002000u)             /* app RAM: free once the app is dead */
#define STACK_TOP 0x20001F00u
#define FL_LO     0x08004000u
#define FL_HI     0x080F5000u
#define FMC       0x40022000u                     /* bank0 regs; bank1 (>= 0x08080000) at +0x40 */
#define BANK1     0x08080000u

void flasher_main(void) __attribute__((noreturn, used));

__attribute__((naked, noreturn)) void flasher_entry(void)
{
    __asm volatile("cpsid i\n"
                   "movw r0, #0x1F00\n"
                   "movt r0, #0x2000\n"
                   "mov sp, r0\n"
                   "b flasher_main\n");
}

static u32 crc32(const volatile u8 *p, u32 n)
{
    u32 c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

/* ---- flash (FMC, STM32F1-compatible register layout) ---- */
static u32 fl_wait(u32 b)
{
    for (u32 n = 0x4000000u; n; n--) {
        u32 s = REG(FMC + 0x0C + b);
        if (!(s & 1u))
            return s & 0x14u;           /* PGERR | WPERR */
    }
    return 0x100u;                      /* busy timeout */
}

static void fl_unlock(void)
{
    if (REG(FMC + 0x10) & 0x80u) { REG(FMC + 0x04) = 0x45670123u; REG(FMC + 0x04) = 0xCDEF89ABu; }
    if (REG(FMC + 0x50) & 0x80u) { REG(FMC + 0x44) = 0x45670123u; REG(FMC + 0x44) = 0xCDEF89ABu; }
}

static void fl_lock(void)
{
    REG(FMC + 0x10) |= 0x80u;
    REG(FMC + 0x50) |= 0x80u;
}

static u32 fl_erase(u32 a)
{
    u32 b = a >= BANK1 ? 0x40u : 0u;
    REG(FMC + 0x0C + b) = 0x34u;
    REG(FMC + 0x10 + b) |= 2u;          /* PER */
    REG(FMC + 0x14) = a;                /* the app's own erase writes ADDR0 for bank1 too */
    REG(FMC + 0x14 + b) = a;
    REG(FMC + 0x10 + b) |= 0x40u;       /* START */
    u32 e = fl_wait(b);
    REG(FMC + 0x10 + b) &= ~2u;
    return e;
}

static u32 fl_prog(u32 a, u16 v)
{
    u32 b = a >= BANK1 ? 0x40u : 0u;
    REG(FMC + 0x0C + b) = 0x34u;
    REG(FMC + 0x10 + b) |= 1u;          /* PG */
    H16(a) = v;
    u32 e = fl_wait(b);
    REG(FMC + 0x10 + b) &= ~1u;
    if (!e && H16(a) != v)
        e = 0x200u;
    return e;
}

static u32 write_block(u32 a)
{
    const u16 *s = (const u16 *)BUF;
    u32 e = 0;
    fl_unlock();
    for (int tries = 0; tries < 2; tries++) {
        e = fl_erase(a) | fl_erase(a + 0x800u);
        for (u32 i = 0; i < BLOCK / 2 && !e; i++) {
            if (s[i] == 0xFFFFu)
                continue;
            if (H16(a + 2 * i) != 0xFFFFu)
                e = 0x400u;
            else
                e = fl_prog(a + 2 * i, s[i]);
        }
        for (u32 i = 0; i < BLOCK / 2 && !e; i++)
            if (H16(a + 2 * i) != s[i])
                e = 0x200u;
        if (!e)
            break;
    }
    fl_lock();
    return e;
}

/* ---- USB device, polled (STM32F1-style USB FS) ---- */
static void ep_out_valid(void)
{
    u32 v = USB_EPR(EP_OUT) & 0xBF8Fu;  /* keep CTRs, type/kind/addr; STAT_RX toggle bits */
    USB_EPR(EP_OUT) = (v ^ 0x3000u) | 0x8080u;
}

static void reply(u8 op, u8 st, u32 a, u32 v)
{
    while ((USB_EPR(EP_IN) & 0x30u) == 0x30u)   /* previous IN still pending */
        ;
    u32 bt = USB_BTABLE, buf = PMA(bt + 8 * EP_IN);
    PMA(buf + 0) = 'S' | ('F' << 8);
    PMA(buf + 2) = op | (st << 8);
    PMA(buf + 4) = a & 0xFFFFu;
    PMA(buf + 6) = a >> 16;
    PMA(buf + 8) = v & 0xFFFFu;
    PMA(buf + 10) = v >> 16;
    PMA(bt + 8 * EP_IN + 2) = 12;
    u32 r = USB_EPR(EP_IN) & 0x8FBFu;
    USB_EPR(EP_IN) = (r ^ 0x0030u) | 0x8080u;   /* STAT_TX = VALID */
}

/* EP0: the app's enumeration stays; this only keeps the host's tty layer happy (cdc_acm sends
 * SET_CONTROL_LINE_STATE / SET_LINE_CODING on every open and close; an unanswered request fails the
 * open, so a host that restarts mid-flash could not reconnect). OUT requests get a ZLP status (after
 * their data stage), IN requests get the line coding or a ZLP, an IN request's status stage nothing. */
static const u8 line_coding[8] = {0x00, 0xC2, 0x01, 0x00, 0, 0, 8, 0};   /* 115200 8N1 */

static void ep0_send(u32 n)
{
    u32 bt = USB_BTABLE, buf = PMA(bt + 0);
    for (u32 i = 0; i < n; i += 2)
        PMA(buf + i) = line_coding[i] | (line_coding[i + 1] << 8);
    PMA(bt + 2) = n;
    u32 r = USB_EPR(0) & 0x8FBFu;
    USB_EPR(0) = (r ^ 0x0030u) | 0x8080u;
}

static void ep0_poll(void)
{
    u32 v = USB_EPR(0);
    if (v & 0x80u)
        USB_EPR(0) = (v & 0x0F0Fu) | 0x8000u;
    if (!(v & 0x8000u))
        return;
    u32 bt = USB_BTABLE, src = PMA(bt + 4);
    u32 n = PMA(bt + 6) & 0x3FFu, w0 = PMA(src), len = PMA(src + 6);
    USB_EPR(0) = (v & 0x0F0Fu) | 0x0080u;
    if (v & 0x0800u) {                          /* SETUP */
        if (w0 & 0x80u)
            ep0_send((w0 >> 8) == 0x21u && len >= 7 ? 7 : 0);   /* GET_LINE_CODING */
        else if (!len)
            ep0_send(0);
    } else if (n) {                             /* OUT data stage done */
        ep0_send(0);
    }
    u32 r = USB_EPR(0) & 0xBF8Fu;
    USB_EPR(0) = (r ^ 0x3000u) | 0x8080u;
}

static u32 le32(const u8 *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((u32)p[3] << 24);
}

void flasher_main(void)
{
    for (u32 i = 0; i < 7; i++)         /* stop every DMA channel: none may write RAM or flash */
        REG(0x40020008u + 20u * i) = 0;
    for (u32 i = 0; i < 5; i++)
        REG(0x40020408u + 20u * i) = 0;

    u8 pkt[64];
    u32 want = 0, pos = 0, baddr = 0, bcrc = 0;
    ep_out_valid();
    for (;;) {
        u32 v = USB_EPR(EP_IN);
        if (v & 0x80u)                  /* CTR_TX: acknowledge */
            USB_EPR(EP_IN) = (v & 0x0F0Fu) | 0x8000u;
        ep0_poll();
        v = USB_EPR(EP_OUT);
        if (!(v & 0x8000u))
            continue;
        u32 bt = USB_BTABLE, src = PMA(bt + 8 * EP_OUT + 4);
        u32 n = PMA(bt + 8 * EP_OUT + 6) & 0x3FFu;
        if (n > 64)
            n = 64;
        for (u32 i = 0; i < n; i += 2) {
            u32 w = PMA(src + i);
            pkt[i] = w & 0xFF;
            pkt[i + 1] = w >> 8;
        }
        USB_EPR(EP_OUT) = (v & 0x0F0Fu) | 0x0080u;   /* clear CTR_RX */

        if (want) {
            u32 m = n < want ? n : want;
            for (u32 i = 0; i < m; i++)
                BUF[pos + i] = pkt[i];
            pos += m;
            want -= m;
            if (!want) {
                u8 st = 0;
                u32 val = 0;
                if (crc32(BUF, BLOCK) != bcrc)
                    st = 1;
                else if ((val = write_block(baddr)) != 0)
                    st = 3;
                reply('D', st, baddr, val);
            }
        } else if (n != 12 || pkt[0] != 'S' || pkt[1] != 'F') {
            reply('?', 0xFF, 0, n);
        } else {
            u8 op = pkt[2];
            u32 a = le32(pkt + 4), x = le32(pkt + 8);
            if (op == 'P') {
                reply('P', 0, (u32)&flasher_entry, VERSION);
            } else if (op == 'C') {
                if ((a & 0xFFFu) || a < 0x08000000u || a >= 0x08100000u)
                    reply('C', 2, a, 0);
                else
                    reply('C', 0, a, crc32((const volatile u8 *)a, BLOCK));
            } else if (op == 'B') {
                if ((a & 0xFFFu) || a < FL_LO || a >= FL_HI) {
                    reply('B', 2, a, 0);
                } else {
                    baddr = a; bcrc = x; want = BLOCK; pos = 0;
                    reply('B', 0, a, 0);
                }
            } else if (op == 'X') {
                reply('X', 0, 0, 0);
                for (u32 t = 0x2000000u; t && (USB_EPR(EP_IN) & 0x30u) == 0x30u; t--)
                    ;
                for (volatile u32 t = 200000u; t; t--)
                    ;
                __asm volatile("dsb");
                REG(0xE000ED0Cu) = 0x05FA0004u;
                __asm volatile("dsb");
                for (;;)
                    ;
            } else {
                reply('?', 0xFE, op, n);
            }
        }
        ep_out_valid();
    }
}
