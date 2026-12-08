"""ulpower: ultra-low TX power -- a ceiling on the PA drive DAC, below the channel's Lo setting.

Tx Power's 2-bit field (record +8 [3:2]) already uses all four values, so a fifth level cannot go
there. Instead this caps apc_dac_write's output, the single funnel every power setting passes
through, so it applies to PTT and to the tnc mod's transmissions alike. Off by default and with no
cap until one is set, because the DAC value Lo corresponds to is not documented anywhere: transmit
once on Lo, read `last` with tools/ulpower.py, then choose. See docs/features.md."""

NAME = "ulpower"
VERSION = 1
RAM = 24                       # struct ul, 8-aligned
SOURCES = ["ulpower.c"]
HOOKS = [
    dict(site=0x0807B248, orig="8af761f8", asm="bl {ul_dac}",
         why="apc_dac_write -> DAC_SetChannel1Data: the only writer of the PA power DAC, so one "
             "hook covers every power setting and every caller including rf_tx_aprs_afsk"),
]

MAGIC = b"UPL1"


def test(e, m, fw):
    s = m["syms"]
    ram = m["ram"]
    wrote = []
    e.stub(fw["DAC_SetChannel1Data"], lambda e: wrote.append((e.arg(0), e.arg(1))))

    # starts from stale RAM, initialises itself, and passes everything through while off
    e.write(ram, b"\x5A" * RAM)
    e.call(s["ul_dac"], 0, 0x0800)
    assert e.read(ram, 4) == MAGIC, "did not initialise its own RAM"
    assert e.r8(ram + 4) == 0, "must default to off"
    assert wrote == [(0, 0x0800)], "off must pass the value through untouched"
    assert e.r16(ram + 8) == 0x0800 and e.r16(ram + 10) == 0x0800, "last/applied recorded"

    # on, but no cap set yet: still a pass-through, so enabling alone cannot change power
    e.w8(ram + 4, 1)
    wrote.clear()
    e.call(s["ul_dac"], 0, 0x0A00)
    assert wrote == [(0, 0x0A00)], "on with cap 0 must not alter the value"
    assert e.r32(ram + 12) == 0, "nothing capped yet"

    # with a cap: above it is clamped, below it is left alone, and the counter only counts clamps
    e.w16(ram + 6, 0x0300)
    for val, want, capped in ((0x0A00, 0x0300, 1), (0x0301, 0x0300, 2),
                              (0x0300, 0x0300, 2), (0x0100, 0x0100, 2), (0, 0, 2)):
        wrote.clear()
        e.call(s["ul_dac"], 0, val)
        assert wrote == [(0, want)], "cap 0x300: %#x -> %#x, got %r" % (val, want, wrote)
        assert e.r32(ram + 12) == capped, "capped counter after %#x" % val
        assert e.r16(ram + 8) == val, "last must record what the radio asked for"
        assert e.r16(ram + 10) == want, "applied must record what was written"

    # the align argument is passed through unchanged, whatever it is
    wrote.clear()
    e.w8(ram + 4, 0)
    e.call(s["ul_dac"], 4, 0x0555)
    assert wrote == [(4, 0x0555)], "align must pass through"

    # off again restores stock behaviour exactly, even with a cap still set
    e.w16(ram + 6, 0x0010)
    wrote.clear()
    e.call(s["ul_dac"], 0, 0x0FF0)
    assert wrote == [(0, 0x0FF0)], "off must ignore the cap"
    return ("caps the PA drive DAC: off and cap-0 pass through untouched, a cap clamps only values "
            "above it, align passes through, the clamp counter counts only clamps, and it "
            "initialises itself from stale RAM")
