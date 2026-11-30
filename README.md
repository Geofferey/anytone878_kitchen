# AnyTone AT-D878UV custom firmware kitchen

Hey folks. An actual human here, writing this with my fleshy phalanges. There are too many LLM
generated project summaries out there. They are difficult to read and frankly it's a bit rude
to expect humans to ingest so much flavourless "documentation". Here's what you need to know:

- This repo is designed to be used with an agent like Claude Code or Codex. Use a good model. Use Linux.
- The idea is that you can point your agent at this repo, plug your radio into your PC and vibe code to your heart's content.
- The difficult bits have been done. You should be able to customize and modify firmware without any reverse engineering experience.

#### Why does this require an AI agent? 
I'm not gatekeeping here, quite the opposite. Rather than provide custom software I believe it's better to provide the community with
a *software factory*(kitchen) that allows everyone, regardless of skill level, to easily develop and utilize their own customizations.
Honestly, the way things are going, this kitchen method could very well could be the future of small OSS projects.

#### Getting started
Once you've plugged this into an agent, the first step is to backup your existing firmware. The second step is to
provide your agent a copy of the Anytone 4.00 firmware, then build and flash the baseline debug firmware. This firmware
has a band-unlocked region 1 and extra functionality to allow the agent to work with the radio.

You can then ask the agent to apply the modifications included in this package, or start developing your own.

Included mod packages:
- Software APRS decoder. Add APRS RX to any 878UV, no bluetooth module required.
- Waterfall spectrum scope with tuning ability. See instructions below.
- Knob scrolls the menus, like Up/Down. See instructions below.
- KISS TNC over the USB cable: APRS clients, packet BBS, Winlink. Turn it on from the main menu. See instructions below.

Fun toys that run on your PC and drive the radio over the USB cable (baseline debug firmware, nothing else to flash):
- `tools/scope.py` turns the radio into a poor man's spectrum analyser. Waterfall right in your terminal, full UHF in a few seconds a sweep. It's no SDR, but it's free.
- `tools/txaudio.py` transmits a WAV file or text-to-speech straight from your PC using only the data cable.

PS: The documentation below SHOULD be sufficient to modify, patch, and flash custom firmware manually.
It's a bit of a slog but it's entirely doable.

## LLM generated text below


**Agents:** start with `CLAUDE.md` (also `AGENTS.md`): bootstrap order, house rules. Then `OVERVIEW.md`, and keep it up to date as you work; it has the rules.

Tools for reverse engineering and modifying the firmware of the AnyTone AT-D878UV (and D878UVII)
DMR/analog handhelds, from Linux:

- **A scripted Ghidra project**: one command imports the stock V4.00 firmware and applies all
  shared annotations (~700 function names, ~60 typed RAM globals, memory map, recovered functions),
  so the decompiler reads `if (screen_id == 0xd) menu_open();` instead of `*DAT_08011204 == '\r'`.
- **A headless Ghidra service** with a small HTTP API, and command-line tools on top of it
  (decompile, xrefs, call sweeps, menu maps, renaming) that work well from scripts and LLM agents.
- **Patch builders** that assemble, place and **emulate** firmware patches before writing an image:
  band unlock (region 1) and a USB debug channel (RAM peek/poke/function call/key injection on the
  running radio) form the baseline; everything else is a **mod** written in C, with its own code,
  RAM, hooks and emulation test, placed in a dedicated area after the stock image
  (`patches/modbuild.py`, `docs/mods.md`).
- **`tools/radio.py`**: talks to the radio over the programming cable: flash firmware, dump the
  SPI NAND, and (with the debug patch) inspect and drive it live.

Written knowledge lives in `docs/`: the RAM debug channel (`debug_channel.md`), the PC/USB
protocol (`pc_link.md`), the menu/UI engine (`ui.md`), the band-unlock patch (`patch.md`), mods
(`mods.md`), APRS and the KISS TNC (`aprs.md`), transmit audio over USB (`tx_audio.md`). `OVERVIEW.md` is a dense map of the whole
firmware (hardware, tasks, RF, DMR chip protocol), written for AI coding agents but useful to humans.

> **The firmware is not included.** It's AnyTone's copyright. Everyone uses their own copy of the
> official V4.00 package; the scripts verify it by hash. Nothing derived from it (Ghidra project,
> builds, decompiles, radio dumps) is committed either; see `.gitignore`.

## Requirements

- Linux, Python 3.10+, `curl`, `clang` (any recent version; compiles mods); `pdftotext` (poppler-utils) for the reference docs.
- The stock firmware package (AnyTone D878UV V4.00, 2025-07-25), which you supply yourself: see `firmware/README.md`.
- For radio work: the AnyTone USB programming cable, and access to the serial device (usually
  membership in the `dialout` group).
- For reverse engineering only: **Ghidra 12.1.x** (release zip from
  github.com/NationalSecurityAgency/ghidra, unzipped to `~/opt/ghidra_12.1.4_PUBLIC` or anywhere
  with `GHIDRA_INSTALL_DIR` pointing at it) and a **JDK 21**. Building mods, flashing and live
  debugging don't need Ghidra.
- Optional: the GhidraMCP extension (LaurieWired, 2.x) if you want Ghidra as an MCP server for an
  AI assistant (`.mcp.json` is local; the harness itself doesn't need it).

## Setup

Build, flash and debug (no Ghidra):

```sh
scripts/setup_venv.sh                      # .venv: capstone, keystone, unicorn, pyserial
scripts/get_firmware.py ~/Downloads/D878UV*.zip   # -> firmware/, hash-checked
.venv/bin/python -I patches/mkpatch_bandunlock.py uv   # baseline, step 1: band unlock
.venv/bin/python -I patches/mkpatch_debug.py           # baseline, step 2: debug channel
.venv/bin/python -I patches/modbuild.py tnc scope knobmenu selfflash   # baseline + mods
scripts/selftest.sh                        # rebuilds everything to pinned hashes; ALL PASSED
```

Reverse engineering, on top of that:

```sh
export GHIDRA_INSTALL_DIR=~/opt/ghidra_12.1.4_PUBLIC
scripts/setup_venv.sh                      # again: adds pyghidra from your Ghidra install
scripts/fetch_refs.sh                      # public datasheets -> docs/ref/ (optional, recommended)
scripts/bootstrap.sh                       # -> work/ghidra, fully annotated (~4 min)
                                           # (or: scripts/project_pack.sh import <shared .gzf>)
scripts/ghidractl start                    # harness API on 127.0.0.1:8081
scripts/selftest.sh                        # now also checks the API
```

Ghidra refuses project paths with a directory starting with `.` (e.g. a clone under `~/.cache`):
keep the checkout, or the project directory you pass to `bootstrap.sh`, on a plain path.

The expected firmware files and hashes are listed in `firmware/README.md` and `tools/hcfg.py`.

**Getting a radio onto the harness** (once): back up the NAND first (`tools/radio.py dump`, see
Radio safety), then flash a build that includes `selfflash` in bootloader mode: `tools/flash.py
out/<build>` asks you to power on holding PTT + PF3. From then on every flash is buttonless.

## Everyday use

```sh
tools/dec.py 40 0x08044cf2         # compact decompile
tools/decr.py menu_open_addr...    # full decompile
tools/fnprofile.py 3 0x0800d8a8    # what is this function about? (callees, strings, menus)
tools/trace.py aprs_rx_frame_byte  # callers, callees, globals touched, decompile (+ unnamed callees)
tools/xrefs.py -w screen_id        # who writes a global (names or addresses)
tools/glob.py 20000F4A aprs_rx_frame_ready u8 "comment"   # name a global, live + globals.txt
tools/ramref.py 0x20000951         # who touches screen_id (-r N: also as a struct field)
tools/txaudio.py --tts "N0CALL test" --yes   # transmit audio through the USB link (docs/tx_audio.md)
tools/callsweep.py 0x0807A6FC      # every AT1846S register write with its constant args
echo "0807bb12 adc_dma_init" | tools/ren.py   # rename, then:
tools/names_snapshot.py            # record names in annotations/names.txt
```

To run a Ghidra script on the project, stop the service first (`scripts/ghidractl stop`), run
`$GHIDRA_INSTALL_DIR/support/analyzeHeadless work/ghidra d878 -process D878UV_V4.00.bin -noanalysis
-scriptPath ghidra_scripts -postScript Script.java args...`, then start it again. Using the Ghidra
GUI is fine too: open `work/ghidra/d878.gpr` while the service is stopped.

## Waterfall scope

Flash an image with the `scope` mod (`patches/modbuild.py aprs_rx scope`, or just `scope`). Then give it a key:
Menu → Settings → Radio Set → Key Func → pick any PF1/PF2/PF3/P1/P2, short or long press → **Predicting**.
"Predicting" does nothing on V4.00, so the mod hijacks it. Yes, it still says Predicting in the menu.
Stock firmware hides it from the key lists; the mod puts it back, second from the bottom (just above Sq Level),
for short and long presses alike. Do this on the radio itself: the CPS key list stops at CDT Scan and doesn't offer it.

From the standby screen press that key. You get a waterfall of whichever band you're on (VHF, the 220 band or UHF).
- Knob moves the cursor; spin it faster to move faster (up to 8 columns per click), slow down for single steps
- Up/Down change the waterfall speed (x1 full resolution .. x8 coarse but fast), shown bottom right
- P2 zooms in 8x around the cursor. At the closest zoom, P2 again tunes the VFO there and drops you out. If you were in channel mode it switches you to VFO first.
- P1 zooms out, and exits from the full band. Exit also exits.
- PTT kicks you out of the scope and transmits as normal on your usual frequency.

Leave without tuning and the radio is exactly as you left it. A row takes about 0.7 s at the default x2 speed and about 1.4 s at x1 full resolution (estimated: ~9 ms per measurement on average, about 2.3x faster than before). While open, the scope switches the chip's AGC to its fast DMR setting and reads each channel early, waiting longer only when a reading might be a weak signal still rising; weak signals now read about 8 dB more accurately than before. This receiver can only measure one 25 kHz channel at a time, so it's never going to be an SDR. `patches/mods/scope/regprobe/` is the kit that found the AGC setting; re-run it on another radio if the scope looks off there.

## Knob scrolls menus

Build the `knobmenu` mod into your image (`patches/modbuild.py aprs_rx scope knobmenu`; it combines with
every other mod) and flash it. Then the channel knob scrolls the menu and the quick pick lists like Up/Down:
clockwise moves down, counter-clockwise moves up. Everywhere else the knob does what it
always did (channel/VFO steps in standby, cursor in the scope). Nothing to set up on the radio. To flip the direction,
swap `KEY_DOWN`/`KEY_UP` in `patches/mods/knobmenu/knobmenu.c`.

## KISS TNC

Build the `tnc` mod instead of `aprs_rx` (it includes the APRS decoder, so the two are either/or):
`patches/modbuild.py tnc scope knobmenu selfflash`, then flash it. A new last row appears in the
main menu, **TNC Mode: Off** (with its own icon); press Enter to toggle it. While it's on, a red
**TNC** shows in the top status row. Turning it on switches dual watch off and makes the main channel
analog (a DMR channel or VFO keeps its frequency); turning it off puts both back exactly as they were.
TNC mode survives power cycles: it's saved with the radio's settings and comes back on at power-up.

While it's on, the USB serial port is a 1200 baud AFSK KISS TNC. Point any KISS application at
`/dev/ttyACM0` (the baud rate doesn't matter): APRS clients, `kissattach /dev/ttyACM0 radio` for the
Linux AX.25 stack, BBS and Winlink clients. Full-length AX.25 frames work both ways, connected mode
included.

- **Receive:** decodes on the main channel (no need for "APRS Receive"). Frames also still go to the radio's own APRS inbox on channels with APRS Receive on.
- **Transmit:** on the main channel's frequency, after waiting for the squelch to close (KISS P and
  SlotTime are honoured). TXDELAY from the host sets the preamble; until it sends one, the APRS
  setting's preamble is used. The radio **refuses to transmit** (drops the frame) while the channel
  has a repeater offset, so a +5 MHz offset can't send your packets off frequency: use a simplex
  channel or VFO.
- **Leaving TNC mode:** the menu row, or from the PC the KISS frame `C0 06 45 58 49 54 C0`
  (SetHardware "EXIT"; `tools/kiss.py off`). The usual KISS "return" command (0xFF) is ignored on
  purpose, since apps send it when they close.
- The CPS programming software doesn't work while TNC mode is on. The debug channel (`radio.py`,
  `flash.py`) does, but only one program can have the port open at a time.

`tools/kiss.py` drives it without touching the radio: `on` (enter TNC mode over USB), `off`,
`status` (mode, counters, last TX frequency), `listen [seconds]` (received frames in TNC2 format),
`send N0CALL APZTNC -p WIDE1-1,WIDE2-1 ">hello"`.

## Working together

- **`annotations/` is the shared brain**, all plain text so git can merge it: `names.txt`
  (function names), `functions.txt` (exact function boundaries), `globals.txt` (RAM variable
  names/types) and `comments.txt`. Your local Ghidra project is rebuilt from them, so everyone's
  project is identical. After renaming, run `tools/names_snapshot.py` (writes names + functions);
  name globals with `tools/glob.py` (applies live and updates `globals.txt`; after a `git pull`,
  `tools/glob.py --apply` brings your project up to date); export
  comments with `ghidra_scripts/ExportComments.java`.
- **Skipping the bootstrap:** `scripts/project_pack.sh export` writes the analyzed project as a
  `.gzf`; the other person runs `scripts/project_pack.sh import file.gzf`. A `.gzf` contains the
  whole firmware image, so pass it privately to someone who has their own firmware copy, never
  via the repo. Merge work through `annotations/`, not by swapping project files.
- Write findings into `docs/` (human write-ups) and `OVERVIEW.md` (the dense map). Describe
  how things work, not the story of finding them.
- Every patch builder must refuse anything but the exact stock image, assert the bytes it
  replaces, prove its patch space is unreferenced (`patches/bandunlock_sigs.unsafe_refs`) and
  emulate its code under unicorn before writing. Add its pinned output hash to
  `scripts/selftest.sh`.
- Commit newly mapped functions and globals (`annotations/`) regularly, not just at the end.
- Run `scripts/selftest.sh` before pushing.

## Radio safety

- Back up first: `tools/radio.py dump out/nand_backup.bin` reads the whole SPI NAND (codeplug,
  calibration/factory block, contacts) in about 15 minutes. It's read-only. The dump contains your
  personal data: keep it out of the repo (it is, under `out/`).
- Flashing: power on holding **PTT + PF3** (red LED blinks; this is the bootloader, which stays
  intact), then `tools/flash.py out/<build>` (it detects bootloader mode itself). A bad image can be fixed the
  same way with the stock `.CDD`. Don't do the PTT+PF1 "Initialize" step unless the radio asks;
  it resets settings and channels.
- **Flashing without buttons** (radio already runs a build with the `selfflash` mod, e.g.
  `patches/modbuild.py tnc scope knobmenu selfflash`): the same `tools/flash.py out/<build>`. Rewrites only the 4 KB blocks that changed
  (`--all`: every block, ~35 s), verifies everything, then reboots. The app stops while it runs; if
  the host side dies mid-way, rerun the same command (it resumes). The bootloader is never touched,
  so PTT+PF3 always remains the way back. It refuses an image without the debug channel or the selfflash mod unless you
  pass `--no-selfflash-ok` (after that, only PTT+PF3 flashing works). `--boot` forces PTT+PF3 mode.
- Live debugging needs the debug-channel firmware: see `docs/debug_channel.md` (build, flash,
  `radio.py peek/poke/call/key/screen`, wire format).
- `radio.py` refuses writes outside RAM and requires `--yes` for anything that changes the radio.
  The `Y` PC command keys the transmitter; nothing in the harness sends it.
- The band-unlock patch opens TX too. Transmit only where your license allows, into a proper
  antenna or dummy load; the PA and harmonic filters are only designed for the stock bands.

## Layout

```
annotations/     names.txt, globals.txt  (shared RE knowledge)
docs/            debug_channel.md, pc_link.md, ui.md, patch.md, stdperiph_order.txt; docs/ref/ = fetched datasheets (ignored)
ghidra_scripts/  Java scripts: bootstrap pipeline + utilities
patches/         patch builders (+ signature/reference-safety helpers)
scripts/         setup_venv, get_firmware, fetch_refs, bootstrap, ghidractl/ghidra_serve, selftest
tools/           Python CLIs (hcfg.py = config, gh.py = API client, radio.py = radio I/O)
firmware/  work/  out/  vendor/   local only (git-ignored)
```

## License

MIT (`LICENSE`), Copyright (c) 2026 MadCamel. It covers this repository's code, annotations and
docs. It does not cover the AnyTone firmware (never included) or the third-party references
`scripts/fetch_refs.sh` downloads into `docs/ref/`, which keep their own licenses.
