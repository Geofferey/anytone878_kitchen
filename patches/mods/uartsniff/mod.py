"""uartsniff: every UART4 byte into a mod-RAM ring, so the host can read what bt_rxbuf hides.

The BHT board passes anything it does not recognise through to the B707 Bluetooth chip, so the
radio can talk to both -- but only replies whose lines start '+', 'O' or 'E' survive
bt_rx_line_byte. This keeps the raw stream. Pairs with `radio.py call uart4_send_byte` to send."""
import struct

NAME = "uartsniff"
VERSION = 1
RAM = 1040                      # struct sniff: 12 B header + 1024 B ring, 8-aligned
SOURCES = ["uartsniff.c"]
HOOKS = [
    dict(site=0x08072B6E, orig="02f054fb", asm="bl {sniff_rx}",
         why="UART4_IRQHandler -> bt_uart4_rx_byte: record the byte first. Hooked here, not inside "
             "bt_uart4_rx_byte, because that drops bytes while bt_rx_hold is set"),
]

MAGIC = b"SNF1"


def test(e, m, fw):
    s = m["syms"]
    ram = m["ram"]
    calls = []
    e.stub(fw["bt_uart4_rx_byte"], lambda e: calls.append(1))

    # mod RAM is not zeroed at boot: start from rubbish and check it initialises itself
    e.write(ram, b"\xA5" * 32)
    e.w8(fw["uart4_rx_char"], ord("A"))
    e.call(s["sniff_rx"])
    assert e.read(ram, 4) == MAGIC, "did not initialise its own RAM"
    assert e.r16(ram + 4) == 1 and e.r16(ram + 6) == 0, "head/wraps after one byte"
    assert e.r32(ram + 8) == 1, "count"
    assert e.r8(ram + 12) == ord("A"), "byte not recorded"
    assert calls == [1], "the stock handler must still run"

    # a whole line, including one that bt_rx_line_byte would have thrown away
    line = b"Set/get SPK Enable\r\n"
    for c in line:
        e.w8(fw["uart4_rx_char"], c)
        e.call(s["sniff_rx"])
    assert e.read(ram + 12 + 1, len(line)) == line, "line not captured verbatim"
    assert e.r32(ram + 8) == 1 + len(line)
    assert len(calls) == 1 + len(line), "every byte must reach the stock handler"

    # wrap: head returns to 0 and wraps counts it, so the host can tell it lost bytes
    for _ in range(1024 - 1 - len(line)):
        e.call(s["sniff_rx"])
    assert e.r16(ram + 4) == 0 and e.r16(ram + 6) == 1, "ring did not wrap cleanly"
    e.call(s["sniff_rx"])
    assert e.r16(ram + 4) == 1 and e.r16(ram + 6) == 1

    # a stale magic must not be trusted: it re-initialises rather than writing at a wild index
    e.w32(ram, 0)
    e.w16(ram + 4, 0xFFFF)
    e.w8(fw["uart4_rx_char"], ord("Z"))
    e.call(s["sniff_rx"])
    assert e.read(ram, 4) == MAGIC and e.r16(ram + 4) == 1 and e.r8(ram + 12) == ord("Z"), \
        "stale RAM must be re-initialised, not used"
    return ("UART4 bytes into a %d-byte ring; self-initialises from stale RAM, records a filtered "
            "line verbatim, wraps with a counter, and always calls the stock handler" % 1024)
