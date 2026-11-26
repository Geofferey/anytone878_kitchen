# regprobe: AT1846S register probe for the scope's RSSI settling

The scope's speed is set by how long the AT1846S's RSSI takes to read true after each retune (an RX
restart). These scripts measure that over the debug channel, search the chip's registers for settings
that shorten it, and check that a candidate is accurate, safe to leave and fully undone by the scope's
exit. They were used to pick `AGC_33` and `DWELL_MS` in `../scope.c`. Register behaviour can differ
between chip batches (`rf_is_1846n`, "1846N" vs older), so re-run them on another radio before trusting
those values there.

Needs: the debug firmware (any mod image) on the radio, USB connected, standby screen, the project
`.venv`. RX only: nothing here writes the TX bit, PA bias (0x0A), GPIOs (0x1F) or the PLL registers.
Results go to `out/regprobe/` (git-ignored).

## Test signals

Edit `EMPTY`, `STRONG`, `PRE` in `probe.py` and the `targets` in the spec files for your location:

- a dead channel per band (two is better: catches spurs and tilt),
- a strong steady carrier (NOAA weather radio works),
- a **weak** steady carrier (~+15 dB). Strong carriers settle fast and hide the problem: on this radio a
  +15 dB carrier needed 15 ms where NOAA at +19 dB was true after 5.

Scores are always relative: a carrier's height above the same band's dead channel, compared with what
stock settings read after 80 ms. A setting that makes every channel read the same level fails, however
"settled" it looks.

## Steps

```sh
PY=.venv/bin/python; R=patches/mods/scope/regprobe
$PY -I $R/health.py [reset]            # receiver OK? (reset = chip reset recipe first)
$R/probectl start                       # 1. single-bit fuzz of every writable register (~45 min,
                                        #    resumable; probectl status / stop)
$PY -I $R/an_fuzz.py out/regprobe/fuzz 30    # rank candidates (settle within +-5 dB, contrast kept)
$PY -I $R/verify.py out/regprobe/v.json $R/specs/verify_agc33.json   # 2. careful re-test, interleaved
$PY -I $R/an_verify.py out/regprobe/v.json                           #    with stock, per band
$PY -I $R/verify.py out/regprobe/w.json $R/specs/verify_weak.json    #    ... with a weak carrier
$PY -I $R/normalcheck.py $R/specs/normal_agc33.json   # 3. does the scope's exit restore every register
                                                      #    (both pages) and stock behaviour?
$PY -I $R/fullsweep.py out/regprobe/s.json $R/specs/sweep_agc33.json # 4. full sweeps vs an 80 ms
$PY -I $R/an_sweep.py out/regprobe/s.json                            #    stock reference
```

Spec syntax (`verify.py`, `fullsweep.py`, `normalcheck.py`): `{"0x33": "0x44dd"}` sets a value,
`"^6"` flips bit 6 of the stock value, `"&0c00=0400"` sets a field, `"p1:07"` is a page-1 register.

## What it found on this radio (V4.00, AT1846S "1846N")

| setting | settles (+-5 dB, incl. +15 dB carrier) |
|---|---|
| stock analog profile (0x33 = 0x4493), averaging 2 | ~27 ms (a +15 dB carrier still 7 dB low at 27 ms) |
| **0x33 = 0x44DD** (stock DMR-profile value), averaging 2 | **~15 ms**; floor and strong carriers from ~6 ms |

Adaptive dwell on top (read at 7 ms, wait to 15 ms only for readings between floor+2 and floor+18 dB):
mean ~8 ms, steady carriers (+11..+40 dB) within +-3 dB, ~11% of channels take the long wait
(`specs/sweep_adaptive.json`, `fullsweep.py` "adaptive" configs).

Bit 6 of 0x33 is the part that matters (0x44D3 / 0x44D5 behave the same); other gain registers, fixed
AGC tables, the 25 kHz profile and averaging 1/3 don't help. The old scope dwell (20 ms, stock AGC)
read a +15 dB carrier ~8 dB low.

## Traps (all hit while building this)

- **Take `at1846_bus_sem`** (`Rig.lock`, `OSSemAccept`/`OSSemPost` over the debug channel) around every
  chip access. The stock profile code switches to register page 1 (0x7F = 1) to write the AGC table; an
  unlocked access in that window reads or writes page 1, which corrupts the AGC table and leaves RSSI
  wrong until a chip reset.
- **Never bulk-write a register snapshot.** 0x1E, 0x2C, 0x7A, 0x20-0x23 and 0x3B are chip state; stale
  values leave the receiver deaf until a chip reset. Restore only what a test changed, then the stock
  retune.
- Reading 0x70, 0x78 or 0x7B wedges the receiver until a chip reset (`NOREAD` in `probe.py`).
- 0x02 / 0x03 act like latches: the effect of a write depends on the chip's state at that moment.
- Dual watch's peeks load the other side's profile into the chip without moving `rf_side`; always retune
  the main side through the stock path before measuring (`Rig.init` does).
- A stock retune rewrites 0x05 (the readback check needs 0x8763) and switches the front ends.
- Twice during the original fuzz the chip sat in a state where RSSI read true from 3-4 ms with no AGC
  hunting, until the next chip reset. It hasn't been reproduced (likely a page-race corruption); see
  OVERVIEW.
