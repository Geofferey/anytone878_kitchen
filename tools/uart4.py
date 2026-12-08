#!/usr/bin/env python3
"""uart4.py : talk to the BHT APRS/Bluetooth board on UART4, and read everything it says back.

    uart4.py ask "AT+VER?"        send a line, then print what came back
    uart4.py send "AT+HELP"       send a line, print nothing
    uart4.py dump                 hexdump the uartsniff ring as it stands
    uart4.py watch [SECONDS]      print bytes as they arrive (default 30 s)

Sending needs the debug channel (it calls uart4_send_byte); reading needs the **uartsniff** mod,
because the stock path hides most replies: UART4_IRQHandler stores every byte at
bt_rxbuf[bt_rx_len], but bt_rx_line_byte only advances that index for lines starting '+', 'O' or
'E', so anything else overwrites itself in place. Asking the board's Bluetooth chip for its help
table over the stock path returns "OK" and nothing else.

The board answers AT+VER?, AT+BTON, AT+BTOFF, AT+DATA and AT+ADATA itself and **passes everything
else through to the B707 Bluetooth chip**, so this reaches both. See docs/aprs.md.

Addresses come from annotations/, translated per model, so this works on a D878UVII too.
"""
import struct
import sys
import time

import hcfg
from radio import Radio

MAGIC = b"SNF1"
HDR = 12                                 # magic, head u16, wraps u16, count u32
RING = 1024


def _name_map():
    names = {}
    for line in (hcfg.ANNOT / "names.txt").read_text().splitlines():
        f = line.split()
        if len(f) == 2:
            names[f[1]] = int(f[0], 16)
    g = {}
    for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            f = s.split()
            if len(f) >= 2:
                g[f[1]] = int(f[0], 16)
    return names, g


def _port_for(model):
    """Addresses for the running model. uviimap needs both stock images; without them, assume UV."""
    names, g = _name_map()
    if model == "uv":
        return names, g
    sys.path.insert(0, str(hcfg.ROOT / "tools"))
    import uviimap
    ram = uviimap.ram_map()
    return ({n: uviimap.port_addr(a, n) for n, a in names.items() if n == "uart4_send_byte"},
            {n: (ram[a][0] if a in ram else a) for n, a in g.items()})


def model_of(r):
    """Which image is running: the mod table's code addresses are the same, so use the stock
    length the image was built from -- the UVII is 64 bytes longer."""
    try:
        cdi_len = struct.unpack("<I", r.peek(hcfg.BASE + 0x104, 4))[0]
    except Exception:
        cdi_len = 0
    return "uvii" if cdi_len and cdi_len > 0xE3600 else "uv"


def sniff_base(r):
    m = r.mods().get("uartsniff")
    if not m:
        raise SystemExit("the running image has no uartsniff mod "
                         "(build one: patches/modbuild.py [--model uvii] uartsniff ...)")
    return m["ram"]


def read_ring(r, base):
    h = r.peek(base, HDR)
    if h[:4] != MAGIC:
        return None, 0, 0, b""
    head, wraps = struct.unpack_from("<HH", h, 4)
    count = struct.unpack_from("<I", h, 8)[0]
    ring = b"".join(r.peek(base + HDR + o, min(64, RING - o)) for o in range(0, RING, 64))
    return head, wraps, count, ring


def linear(head, ring):
    """The ring oldest-first."""
    return ring[head:] + ring[:head]


def show(b):
    return "".join(chr(c) if 32 <= c < 127 else "." for c in b)


def send(r, send_fn, text):
    for ch in text.encode():
        r.call(send_fn, ch)
        time.sleep(0.005)


def main():
    args = sys.argv[1:]
    if not args or args[0] not in ("ask", "send", "dump", "watch"):
        sys.exit(__doc__)
    cmd = args[0]
    r = Radio()
    try:
        model = model_of(r)
        names, g = _port_for(model)
        send_fn = names["uart4_send_byte"]
        base = sniff_base(r) if cmd in ("ask", "dump", "watch") else None
        if cmd == "send":
            send(r, send_fn, args[1] + "\r\n")
            return
        if cmd == "dump":
            head, wraps, count, ring = read_ring(r, base)
            if head is None:
                print("ring not initialised yet (no UART4 traffic since boot)")
                return
            data = linear(head, ring).lstrip(b"\0")
            print("%d bytes seen, %d wrap(s)\n" % (count, wraps))
            print(show(data))
            return
        if cmd == "watch":
            secs = float(args[1]) if len(args) > 1 else 30.0
            _, _, c0, _ = read_ring(r, base)
            t0 = time.time()
            print("watching %.0f s (model %s)..." % (secs, model))
            while time.time() - t0 < secs:
                head, wraps, count, ring = read_ring(r, base)
                if count != c0:
                    n = min(count - c0, RING)
                    sys.stdout.write(show(linear(head, ring)[-n:]))
                    sys.stdout.flush()
                    c0 = count
                time.sleep(0.2)
            print()
            return
        # ask: clear nothing, just note where the ring was, send, then show what is new
        _, _, c0, _ = read_ring(r, base)
        send(r, send_fn, args[1] + "\r\n")
        deadline = time.time() + 3.0
        while time.time() < deadline:
            head, wraps, count, ring = read_ring(r, base)
            if count > c0:
                time.sleep(0.6)                      # let the rest of the reply land
                head, wraps, count, ring = read_ring(r, base)
                n = min(count - c0, RING)
                got = linear(head, ring)[-n:]
                print("-> %r" % (args[1] + "\\r\\n"))
                print("<- %s" % show(got))
                return
            time.sleep(0.1)
        print("-> %r" % args[1])
        print("<- (nothing)")
    finally:
        r.close()


if __name__ == "__main__":
    main()
