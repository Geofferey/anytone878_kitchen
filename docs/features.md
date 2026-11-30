# Features: how to use them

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

