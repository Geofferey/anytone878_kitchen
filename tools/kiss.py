#!/usr/bin/env python3
"""kiss.py : drive the tnc mod (patches/mods/tnc) from the host, no hands on the radio.

  kiss.py status                     TNC state and counters (debug peek; works in either mode)
  kiss.py on                         enter TNC mode over the debug channel (same path as the menu row)
  kiss.py off                        leave TNC mode with the KISS exit frame  C0 06 'EXIT' C0
  kiss.py send SRC DST [-p VIA,..] TEXT   transmit one UI frame (TNC mode)
  kiss.py listen [SECONDS]           print received frames in TNC2 format (TNC mode)
  kiss.py freq MHZ                   retune the main side, simplex (VFO mode only)
  kiss.py raw HEX                    write raw bytes (e.g. a hand-made KISS frame)

For real packet work (BBS, Winlink, APRS clients) point the application at the serial port as a
KISS TNC, e.g.  kissattach /dev/ttyACM0 radio  (any baud: it's USB CDC).
"""
import struct
import sys
import time

import afsk1200 as A
from radio import Radio

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
MAGIC = b"TNC1"
STATES = ["idle", "ready (waiting for a clear channel)", "keyed", "sending"]


def kiss(cmd, body):
    out = bytearray([FEND, cmd])
    for b in body:
        out += bytes([FESC, TFEND]) if b == FEND else bytes([FESC, TFESC]) if b == FESC else bytes([b])
    return bytes(out + bytes([FEND]))


def find(r):
    m = r.mods().get("tnc")
    if not m:
        raise SystemExit("the running image has no tnc mod")
    ram = r.peek(m["ram"], m["ram_len"])
    k = ram.find(MAGIC)
    if k < 0 or k % 8:
        raise SystemExit("TNC state not initialised yet")
    return m["ram"] + k


def status(r):
    a = find(r)
    b = r.peek(a, 72)
    on, ts, persist, slot, txdelay = b[4], b[5], b[9], b[10], b[15]
    loops, _, _, saved, ours, rxf, rxd, txf, txd = struct.unpack_from("<9I", b, 36)
    print("TNC mode %s, TX %s" % ("ON" if on else "off", STATES[ts] if ts < 4 else ts))
    print("KISS P %d, SlotTime %d, TXDELAY %s" % (persist, slot, txdelay * 10 if txdelay else "APRS setting"))
    print("RX frames %d (dropped %d), TX frames %d (dropped %d); last TX %.5f MHz" % (rxf, rxd, txf, txd, ours / 1e5))
    return a


def unkiss(buf):
    """-> (frames, rest)"""
    frames = []
    while True:
        i = buf.find(bytes([FEND]))
        if i < 0:
            return frames, b""
        j = buf.find(bytes([FEND]), i + 1)
        if j < 0:
            return frames, buf[i:]
        raw, buf = buf[i + 1:j], buf[j:]
        if not raw:
            continue
        out, esc = bytearray(), False
        for b in raw:
            if esc:
                out.append(FEND if b == TFEND else FESC if b == TFESC else b)
                esc = False
            elif b == FESC:
                esc = True
            else:
                out.append(b)
        frames.append(bytes(out))


def main():
    a = sys.argv[1:]
    if not a:
        raise SystemExit(__doc__)
    r = Radio()
    if a[0] == "status":
        status(r)
    elif a[0] == "on":
        t = find(r)
        r.poke(t + 17, b"\x02")              # request: p3 enters TNC mode, as the menu row does
        time.sleep(0.5)
        status(r)
    elif a[0] == "off":
        r.s.write(kiss(0x06, b"EXIT"))
        r.s.flush()
        time.sleep(0.3)
        status(r)
    elif a[0] == "send":
        path = []
        if "-p" in a:
            k = a.index("-p")
            path = a[k + 1].split(",")
            del a[k:k + 2]
        src, dst, text = a[1], a[2], " ".join(a[3:])
        f = A.ax25_ui(src, dst, path, text.encode())[:-2]
        r.s.write(kiss(0x00, f))
        r.s.flush()
        print("sent %d bytes: %s" % (len(f), A.tnc2(f)))
    elif a[0] == "listen":
        end = time.time() + (float(a[1]) if len(a) > 1 else 1e9)
        buf = b""
        r.s.timeout = 0.2
        while time.time() < end:
            buf += r.s.read(512)
            frames, buf = unkiss(buf)
            for f in frames:
                if f[0] & 0x0F == 0:
                    try:
                        print(time.strftime("%H:%M:%S"), A.tnc2(f[1:]))
                    except Exception:
                        print(time.strftime("%H:%M:%S"), "undecodable", f[1:].hex())
                    sys.stdout.flush()
    elif a[0] == "freq":
        if len(a) < 2:
            raise SystemExit("freq needs a frequency in MHz, e.g. 144.390")
        mhz = float(a[1])
        tenhz = int(round(mhz * 100000.0))
        if not 1000000 <= tenhz <= 60000000:
            raise SystemExit("%.4f MHz is outside what the radio will accept" % mhz)
        r.s.write(kiss(0x06, b"FREQ%d" % tenhz))
        r.s.flush()
        time.sleep(0.6)
        print("asked for %.5f MHz (simplex: the channel's offset is zeroed)" % (tenhz / 100000.0))
        print("the main side must be in VFO mode, or it is refused so the codeplug is not touched;")
        print("the region's band plan still clamps it. Check with: radio.py peek 0x200003c4 4")
    elif a[0] == "raw":
        r.s.write(bytes.fromhex(a[1]))
        r.s.flush()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
