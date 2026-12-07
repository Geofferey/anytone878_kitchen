# Mods

A **mod** is a self-contained piece of new firmware code: its own C source, its own RAM, its own
hooks into the stock firmware, and its own emulation test. Mods are built on top of the **baseline**
(band-unlock r1 + the USB debug channel), which every patched image has.

```sh
patches/modbuild.py --list               # available mods
patches/modbuild.py capture              # -> out/D878UV_V4.00_base+capture/  (.CDD/.CDI/.spi/.bin, mods.map)
patches/modbuild.py A B                  # several mods in one image (if their hooks don't overlap)
tools/flash.py out/D878UV_V4.00_base+capture   # add selfflash to the build to keep buttonless flashing
tools/radio.py mods                      # what a running radio has installed
```

## Building for a D878UVII

    .venv/bin/python -I patches/modbuild.py --model uvii tnc      # toolsuild.ps1 mods tnc -Model uvii

Mods are written once, against D878UV addresses. For a UVII build `tools/uviimap.py` derives
everything model-specific from the two stock images: each hook's site and its `orig` bytes (the
bytes change whenever the branch's own offset does, and the ported site's `bl` target is checked to
be the UVII equivalent of the UV callee, so a hook cannot silently land on a different call), every
firmware symbol, and every RAM global. `IMG_END` is the stock image's own length and the mod RAM
base is its initial SP, so neither is written down twice.

Two things to know before trusting a UVII build:

- **RAM moves, selectively.** 155 globals are at the same address, 55 are at `+0x13c`. There is no
  address threshold that separates them, so each is resolved from its own references. `pc_buf` is
  the one to remember: it moves while the code around it looks identical.
- **Some functions do not map, because the hardware differs.** The `nand_*` and `talkgroup_*`
  clusters and `bt_probe` are genuinely different code (larger flash, a bigger contact database,
  Bluetooth fitted). A mod that calls into one of those will fail to link rather than build against
  a wrong address — which is the intended outcome.

`scripts/selftest.sh` pins the UVII debug channel and `base+tnc` images by sha256 and runs
`uviimap.py --selftest`, so a change that quietly moves an address is caught there.

## Toolchain

Needs **clang 14** (`apt install clang-14`; it only compiles, the harness links). The version
matters: the sha256s `scripts/selftest.sh` pins are clang 14's output, and another version compiles
the same C into different bytes, so every mod image changes hash. `hcfg.CLANG` prefers `clang-14`
when it is installed and falls back to plain `clang`; `D878_CLANG` overrides it.

## Where mods live

| | Address | Notes |
|---|---|---|
| Mod area header | flash 0x080E7800 | `D878MODS`, format, count, then one 32-byte entry per mod (name, version, code and RAM ranges) |
| Mod code | flash 0x080E7C00 … 0x080F57FF | ~55 KB; past the end of the stock image, never touched by the firmware |
| Mod RAM | 0x20015720 … 0x20017FFF | ~10 KB above the initial stack pointer; each mod gets its own slice |

Patched images are therefore longer than stock (the area is padded with 0xFF, which also wipes
whatever older firmware left there). The bootloader accepts that: it writes any address it's sent and
doesn't check the image at boot. Flashing a stock image afterwards leaves the old mod code in that
area, but nothing calls it.

## Writing a mod

```
patches/mods/<name>/
  mod.py      NAME, VERSION, RAM (bytes), SOURCES (one .c file), HOOKS, test()
  <name>.c    the code; #include "fw.h"
```

- **Firmware access by name.** `patches/mods/fw.h` declares firmware functions and globals; the
  builder resolves each name from `annotations/names.txt` / `globals.txt`. To use something new,
  name it in Ghidra (`tools/ren.py`, `tools/glb.py`), then declare it in `fw.h`.
- **State** goes in the mod's RAM slice: `MOD_RAM` … `MOD_RAM_END`, typically
  `#define S ((volatile struct state *)MOD_RAM)`. No writable C globals (the build refuses them).
  The slice isn't cleared at boot; initialise it yourself.
- **Hooks** are byte patches at a stock address, written as Thumb assembly where `{symbol}` means a
  symbol of this mod:
  `dict(site=0x08004A4C, orig="032801d106f092f8", asm="nop\nnop\nbl {cap_tim6}", why="…")`.
  The builder checks the original bytes, checks the site isn't touched by the baseline or another
  selected mod, and requires the replacement to be exactly as long as the original.
- **`test(e, m, fw)`** runs the built image under unicorn (`patches/modemu.py`): stub firmware
  functions, enter at the hook site, check the mod's behaviour. A mod without a meaningful test
  shouldn't be flashed.
- **`prebuild(gen)`** (optional, in mod.py) runs before compiling; files it writes into `gen` are on the
  include path (the selfflash mod generates its flasher blob header this way).
- Interrupt code stays integer-only.

## Independence

Mods don't call each other or share RAM. If two mods need the same hook site they are
**either/or**: the builder refuses to combine them.

| Mod | What | Notes |
|---|---|---|
| `aprs_rx` | analog APRS receive on the MCU (`docs/aprs.md`) | either/or with `capture` (TIM6 dispatch) and `tnc` |
| `tnc` | KISS TNC on the USB port, AFSK1200, full-length AX.25 (APRS, BBS, Winlink); main-menu row "TNC Mode" with its own icon; host tool `tools/kiss.py` (`docs/aprs.md`) | includes `aprs_rx.c` (same demod and hooks), so either/or with `aprs_rx` and `capture` |
| `capture` | squelch-triggered RX audio recorder for APRS development (`tools/aprscap.py`) | either/or with `aprs_rx` and `tnc` |
| `scope` | on-radio spectrum waterfall of the current band (VHF / mid / UHF); open with key function 55 "Predicting" on any PF/P key, knob = cursor, P2 = zoom in (finest level tunes the VFO there; from channel mode it switches to VFO first), P1 = zoom out / exit, Exit exits, PTT exits and transmits. Without a tune the radio is left exactly as it was (`patches/mods/scope/hwtest.py` diffs it on hardware) | combines with either; hooks p10 key/PTT calls and p12 `ui_render` |
| `knobmenu` | the channel knob scrolls the menu (screen 0x0D), quick list pickers (0x0F) and screen 0x1C as Down (clockwise) / Up (counter-clockwise); all other screens get the stock knob keys | combines with all; hooks the two `key_post_wait` calls in `encoder_poll` (p14), no RAM |
| `selfflash` | carries the buttonless flasher (`patches/selfflash/flasher.c`, pre-linked at 0x20003000 by `prebuild`) in flash; `tools/selfflash.py` calls its loader instead of uploading the flasher into mod RAM. Build it into every image you want to self-flash from | no hooks, no RAM; the loader must be the mod's first code |
