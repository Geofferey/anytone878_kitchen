#!/usr/bin/env python3
"""ulpower.py : drive the ulpower mod -- an ultra-low TX power ceiling, below the channel's Lo.

    ulpower.py status            on/off, the ceiling, and what the radio last asked for
    ulpower.py off              stock behaviour
    ulpower.py on CAP           cap the PA drive DAC at CAP (decimal or 0x...)
    ulpower.py on half          cap at half of the value last seen
    ulpower.py watch [SECONDS]  print the drive value as it changes (transmit while this runs)

Tx Power's own field (Chan Set 7, record +8 [3:2]) has all four of its values taken by Lo/Mi/Hi/
Turbo, so this works one level down instead: it caps `apc_dac_write`'s output, the single funnel
every power setting passes through, which also covers the tnc mod's transmissions.

**Choose the cap from a measurement, not a guess.** The DAC value Lo corresponds to is not
documented. Transmit briefly on Lo, run `status` to see what the radio asked for, then set a cap
below it. Power is not linear in DAC units, so verify with a meter or a dummy load if it matters.

The ceiling lives in mod RAM: it survives a warm reset but not a power cycle, so it is off again
after the radio is switched off and on.
"""
import struct
import sys
import time

from radio import Radio

MAGIC = b"UPL1"


def find(r):
    m = r.mods().get("ulpower")
    if not m:
        raise SystemExit("the running image has no ulpower mod "
                         "(build one: patches/modbuild.py [--model uvii] ulpower ...)")
    return m["ram"]


def read(r, base):
    b = r.peek(base, 20)
    if b[:4] != MAGIC:
        return None
    on = b[4]
    cap, last, applied = struct.unpack_from("<HHH", b, 6)
    capped = struct.unpack_from("<I", b, 12)[0]
    return dict(on=on, cap=cap, last=last, applied=applied, capped=capped)


def show(s):
    if s is None:
        print("not initialised yet: the radio has not set TX power since boot "
              "(transmit once, then try again)")
        return
    print("ultra low: %s" % ("ON" if s["on"] else "off"))
    print("  ceiling        %s" % ("not set (pass-through)" if not s["cap"] else
                                   "%d (%#06x) DAC units" % (s["cap"], s["cap"])))
    print("  radio asked    %d (%#06x)" % (s["last"], s["last"]))
    print("  actually set   %d (%#06x)" % (s["applied"], s["applied"]))
    print("  times clamped  %d" % s["capped"])


def main():
    args = sys.argv[1:]
    if not args or args[0] not in ("status", "on", "off", "watch"):
        sys.exit(__doc__)
    r = Radio()
    try:
        base = find(r)
        if args[0] == "status":
            show(read(r, base))
            return
        if args[0] == "off":
            r.poke(base + 4, b"\0", False)
            show(read(r, base))
            return
        if args[0] == "watch":
            secs = float(args[1]) if len(args) > 1 else 30.0
            t0, seen = time.time(), None
            print("watching %.0f s -- transmit now" % secs)
            while time.time() - t0 < secs:
                s = read(r, base)
                if s and (s["last"], s["applied"]) != seen:
                    seen = (s["last"], s["applied"])
                    print("  asked %#06x  set %#06x  clamped %d" % (s["last"], s["applied"], s["capped"]))
                time.sleep(0.2)
            return
        # on
        if len(args) < 2:
            sys.exit("on needs a ceiling: a number, or 'half' to use half of the last value")
        s = read(r, base)
        if args[1] == "half":
            if not s or not s["last"]:
                sys.exit("nothing measured yet: transmit once on Lo, then 'on half'")
            cap = s["last"] // 2
        else:
            cap = int(args[1], 0)
        if not 0 < cap <= 0xFFF0:
            sys.exit("ceiling out of range (1..0xFFF0 DAC units)")
        r.poke(base + 6, struct.pack("<H", cap), False)
        r.poke(base + 4, b"\1", False)
        show(read(r, base))
        print("\nverify with a meter or a dummy load before relying on it: output power is not "
              "linear in DAC units.")
    finally:
        r.close()


if __name__ == "__main__":
    main()
