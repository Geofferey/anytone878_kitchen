# APRS in the V4.00 firmware

## Summary

The stock firmware has a complete **analog APRS receive stack**: AX.25 parsing, FCS check, source
filter, Mic-E, compressed and uncompressed positions, PHG and course/speed, messages with an
automatic ack, a NAND inbox with A/B-banked ring storage, distance and bearing to your GPS fix, and
the receive popup and inbox menus. It does **no demodulation**. The AFSK1200 demodulation and HDLC
deframing happen on an external module (the "APRS board", whose version shows as `Aprs Bord Ver`).
That module sends each frame to the MCU over UART4 as `+APRS:` followed by the raw AX.25 bytes. A
D878UV without that module never receives a frame, and the firmware hides the receive menus.

APRS **transmit** is generated on the MCU (`sig_seq` states 14–16: TIM output-compare + DMA PWM
AFSK) and needs no module.

So making APRS RX work needs two things:
1. An AFSK1200 demodulator on the MCU. Its input is the RX audio already sampled on PC0.
2. A shim that hands each decoded frame to the existing parser and makes the firmware believe an
   APRS board is fitted. The firmware then provides every screen and the storage.

## Stock data path (module → UI)

```
UART4_IRQHandler                       byte -> bt_rxbuf[bt_rx_len]
 └ bt_uart4_rx_byte      0x0807521A    drops bytes while bt_rx_hold != 0
   └ bt_rx_line_byte     0x080751AA    a line starts with '+', 'O' or 'E'; len capped at 200
     ├ at len 6: aprs_rx_check_prefix 0x080756A2   "+APRS:" -> aprs_rx_in_frame = 1
     ├ else    : bt_rx_line_at_byte   0x08075194   (BT AT responses)
     └ aprs_rx_frame_byte   0x080756D2
         state: wait 0x03 -> wait 0xF0 -> wait '~' with len > 9
         copy bt_rxbuf -> aprs_rx_frame (0x2000C10F, 300 B), aprs_rx_frame_len = len-4
         aprs_rx_frame_ready = 1  only if
           rf_chan_rec[0x21] bit 5 (channel "APRS Receive" on) && channel analog
           && aprs_tx_holdoff == 0 && ana_rx_audio_open (squelch + CTCSS/DCS open)

task_p14_housekeeping_loop 0x08029DAC  (every 2 ticks = 10 ms)
 └ aprs_rx_frame_process   0x08078620  (no-op unless aprs_rx_frame_ready)
     find '~' in the first 10 bytes = frame start
     ax25_fcs_check 0x0807699C: scan for 03 F0 then the closing '~'; CRC-16/X.25
         (crc16_x25 0x0806E000, table 0x080B2A88, FCS low byte first)
         failure is ignored when aprs_pass_all (menu "APRSPassAll") is set
     dest/src callsigns (>>1) + SSIDs -> aprs_dst_call / aprs_src_call
     aprs_src_filter_match 0x08076A26  (Info Filter: 32-entry list, when aprs_filter_on)
     digipeater path -> aprs_digi_path_split (4 × 9 chars)
     needs ctl 0x03, pid 0xF0; data-type whitelist ! = @ / ; ) ` ' 0x1C 0x1D : T > _ $ space }
     '}' third-party (aprs_3rdparty_hdr_scan), Mic-E (aprs_parse_mice: lat from dest call),
     compressed (aprs_parse_compressed: base91), PHG/course (aprs_parse_phg_ext),
     ':' message -> aprs_msg_is_for_me (own call 0x2000A48D, SSID 0x2000A493)
     aprs_calc_dist_bearing (uses GPS fix)
     aprs_rx_kind 0: aprs_info_build_record -> aprs_info_store_append
     aprs_rx_kind 2: aprs_sms_build_record  -> aprs_sms_store_append
     message to me: aprs_msg_send_ack -> rf_cmd_post(0x16) (AFSK TX)
     aprs_rx_show 0x08076CA4: screen_id 0x0C popup (also from menus 0x0D–0x0F)
     bt_rx_reset
```

**Stock limitation:** the stream ends a frame at the first `~` after `03 F0`. A `0x7E` byte in
the info field truncates the frame, and the FCS check then fails. A software decoder that writes
`aprs_rx_frame` directly avoids this, because it doesn't need the `~` delimiter.

### Inbox storage (SPI NAND, logical addresses)
| Area | Bank A / B | Unit |
|---|---|---|
| Info index, records 0–255 | 0x2BC0000 / 0x2BE0000 | 32 B per entry (`aprs_info_index_read16` reads the length; ≤ 0x208 = used) |
| Info index, records 256–511 | 0x2C00000 / 0x2C20000 | 32 B |
| Info records 0–255 | 0x2C40000 / 0x2C60000 | 256 B (`aprs_info_record_write`) |
| Info records 256–511 | 0x2C80000 / 0x2CA0000 | 256 B |

There are 512 records in two halves of 256. When a half fills, the firmware erases the idle bank
and swaps the bank flags (0x20000FDE–FE1). `aprs_info_store_scan` (boot) binary-searches the index
for the fill level. If `aprs_board_present` is 0, it sets the count to 0. The SMS inbox has its own
counters (0x20000FE4–FEA).

## Board detection and UI gating

`main` → `bt_board_probe` 0x0807455A: power on the module (PE15), UART4 at **115200**, send
`AT+VER?` up to 5 times. Any reply sets `bt_module_ok`. A version reply that starts with `APRS`
sets `aprs_board_present` and stores the `Vxxx` version for "Aprs Bord Ver". No reply turns PE15
off. `main` then calls `bt_probe` (binary-protocol module, UART4 at 9600).

When `aprs_board_present == 0`:
- APRS top menu (`menu_L2_show` + remap 0x080461E8): **Ana APRS Info** is hidden.
- Channel settings (`menu_L3_show`, remaps 0x0804C0A4 / 0x080507F2 around field 0x33): **APRS
  Receive** (Off / On / On(Mute)) is hidden. This is channel record +0x21 bit 5.
- `key_aprs_info_open` 0x08014D7C (key/PF function) only sets an error code.
- `aprs_info_store_scan` reports an empty inbox.

Every Bluetooth path that reads `aprs_board_present` (`bt_power_apply`, `aprs_board_bt_switch`)
first checks `bt_module_ok == 1`. On a radio with no module, forcing `aprs_board_present = 1`
therefore only unhides the APRS UI.

## The BHT board and its Bluetooth chip

From the vendor update files (`BHT_BOARD_H_V2.00_20230417` = `APRS_REC_HT.bin`,
`BHT_BOARD_V2.00_M_20230923` = `APRS_REC.bin`, tag `A-BOARD V200`, and
`B707_Audio_AGHF_ET12_QX-V10046.bin`). Read on a D878UVII that has the board fitted:
`bt_module_ok = 1`, `aprs_board_present = 1`, `bt_rxbuf` holding `~APRS:`.

There are **two** processors out there, not one:

    radio  --UART4--> BHT board (Cortex-M, 12 KB at 0x2000) --UART--> B707 BT chip (Broadcom)

The board's own image is `APRS_REC`: it demodulates APRS and pushes frames up. Its byte sender
(`0x4a7e`) takes a **UART index in r0**, and `0x47b8` walks a table of exactly two UART descriptors
at `0x20000060` (20 bytes each). Port **1 is the radio** — `+APRS:` (`0x4844`) and the `~`-framed
AX.25 body (`0x4818`) both go out with r0=1. Port **0 is the BT chip**.

### What the board accepts that the radio never sends

The radio only ever sends `AT+BTON`, `AT+BTOFF`, `ATEST=1` and `AT+VER?`. The board also parses:

| command | effect |
|---|---|
| `AT+DATA` (7 chars) | mode byte `0x2000003d` = 1 |
| `AT+ADATA` (8 chars) | mode byte = 2 |
| `AT+WIDE=` | not traced; on an APRS board, most likely the AFSK/filter width |

In mode 1 the board reads a **two-digit decimal length** at character positions 12–13 (positions
7–11 are not yet identified), buffers the payload into a 512-byte ring at `0x200007ee`, and commits
it at `0x4020` into a **20-slot queue** (start/end offset arrays at `0x200009ee` / `0x20000a16`,
message counter `0x20000034`). The drain at `0x4600` copies the message out and writes it byte by
byte to **port 0** — i.e. straight at the BT chip, uninterpreted.

`AT+DATA` looked from the disassembly like a transparent relay to the chip. Driving it on real
hardware says otherwise: it flushes the board's queue into the **APRS receive path, back to the
radio**, and the payload sent does not appear in what comes out. Treat the port identification above
as unconfirmed -- the one thing measured is that the data ends up at the radio, not at the chip.

Replies come back the other way as `+DATA` / `+ADATA` lines on port 1. **The radio firmware does not
parse those** — `bt_parse_at_response` knows `+APRS:`, `+CONN`, `+PTT…`, `+VER` and nothing else —
so reading them needs a mod hooking `bt_uart4_rx_byte`.

### The B707 chip

A Broadcom-based dual-mode module running Audio Gateway / Hands-Free firmware. Its commands are
`AT<name>:` (format string `AT%s:`) and it ships a help table, so the vocabulary is readable
straight out of the image:

    +HELP Help                 +SCAN    Scan BR dev        +DATA    LE Data
    +VER  Firmware Version     +LESCAN  Scan LE dev        +PTTNAME Get PTT Name
    +MAC  MAC Address          +CONN    Connect BR Dev     +PTTBATT Get PTT Battery value
    +DNAME BR/EDR Name         +DISC    Disconnect BR Dev  +PTTLPMT Set/get PTT LPM Time
    +LENAME LE Name            +LEDISC  Disconnect LE Dev  +AGHF    Set/get AG or HF
    +URATE Uart Baudrate       +PIN     Set pin code       +ADV     LE visable
    +FC    Uart flow control   +ATEST   Audio Test         +HFDISCOVER Set HF discoverability
    +SPKGAIN/+MICGAIN/+SPKEN/+MICEN/+AUTOCONN/+HFREQ

It also has an **SPP server** (`BRCM SPP SERVER`, events `+SPCONN:%s,SPP Server` and
`+SPDISC:…`), and emits the HFP/`+CIND:`/`+BRSF:`-class responses that go with the headset profile.
The wireless PTT button is a BR device the chip pairs with and reports upward as `+PTTKEY` /
`+PTT=P` / `+PTT=R`, which is what `bt_parse_ptt_key` 0x080739FE consumes.

Note the name collision: the **board's** `AT+DATA` relays bytes one hop; the **chip's** `AT+DATA:`
is described as "LE Data" and sends them over the air. They are different commands on different
links.

The vendor's `OTA _New tool_V3.0.apk` flashes the chip over **BLE GATT**, not SPP — it uses
`BluetoothGatt*`/`startLeScan` with custom service UUIDs (`258EAFA5-E914-47DA-95CA-C5AB0DC85B11`,
`347f7608-…`, `92e86c7a-…`, `9e5d1e47-…`, `e3dd50bf-…`) and classes `OtaBluetooth`, `OtaUpgrader`,
`OtaUpgraderMCU`. There is no SPP UUID or `createRfcommSocket` anywhere in it. So the phone reaches
the chip directly and the board UART is not the flashing path the app uses.

### Reading what the board says: the uartsniff mod

The board parses AT commands itself. **It does not pass anything through to the B707** -- an
earlier reading here said it did, inferred from `+ERROR` replies that turned out to be the board's
own. Sending needs nothing new:

    radio.py call uart4_send_byte 0x41        # one byte; tools/uart4.py does whole lines

Reading is the problem. `UART4_IRQHandler` stores every byte in `uart4_rx_char` (0x20000EB0) and
also at `bt_rxbuf[bt_rx_len]` — but `bt_rx_line_byte` only advances `bt_rx_len` for lines starting
`+`, `O` or `E`, so any other line overwrites itself in place. Asking the chip for its help table
returns `OK` and nothing else, because every descriptive line is discarded.

`uartsniff` keeps the raw stream: one hook on `UART4_IRQHandler`'s `bl bt_uart4_rx_byte`
(0x08072B6E; UVII 0x08072B72) copies each byte into a 1024-byte ring in mod RAM, then runs the stock
handler unchanged. Hooked there rather than inside `bt_uart4_rx_byte`, which drops bytes while
`bt_rx_hold` is set — exactly while a reply is being processed. It runs in the UART4 ISR, so it does
no OS calls and no floating point.

    patches/modbuild.py --model uvii tnc uartsniff     # independent hooks, they combine
    tools/uart4.py ask "AT+VER?"                       # send a line, print the reply
    tools/uart4.py watch 30                            # everything the board/chip says
    tools/uart4.py dump                                # the ring as it stands

Measured on a fitted D878UVII with the sniffer running, which is ground truth rather than whatever
`bt_rxbuf` happens to be showing:

| sent | reply |
|---|---|
| `AT+VER?` | `+VER:APRSV200ET12_AQQX_V10034` -- board version **and** chip version |
| `AT+BTON` / `AT+BTOFF` | `+BTON` / `+BTOFF` |
| `AT`, `AT+MAC`, `AT+HELP`, `AT+WIDE=1` | `+ERROR:2` |
| `ZZZZ` (not AT at all) | nothing, silently ignored |
| `AT+DATA:` + 4 chars + NN + payload | a `+APRS:` line of ~200 stale bytes ending `~` |

So `+ERROR:2` is the **board's** unknown-command error, and the only commands it honours are
`AT+VER?`, `AT+BTON`, `AT+BTOFF` and the `AT+DATA`/`AT+ADATA` pair. `AT+DATA:` is accepted without
error but acts as a **flush**: the board emits its queue into the APRS receive path, back to the
radio. The payload we send does not appear in it, so the content is not ours to choose. Drop the
colon and it errors, so the colon is part of the command.

**Consequence: the B707's command interface is not reachable from the radio.** The chip's help table
(`AT+HELP`, `AT+DATA:` "LE Data", the SPP server) is real, but nothing on the UART4 side carries a
command to it, so a Bluetooth TNC cannot be driven this way. Patching the board to add a transparent
bridge is the only route left -- it is wire-flashable with its bootloader below 0x2000, so the risk
is low -- but that is a project, not a tweak, and the USB TNC already works.

### Could a TNC run over Bluetooth?

Every hop is accounted for, and nothing so far rules it out:

    radio mod --AT+DATA<len><payload>--> board --payload, raw--> chip --SPP or AT+DATA:--> host

What would have to be settled first, in order of risk:
1. The chip's data path: whether UART bytes are bridged transparently once `+SPCONN` reports an SPP
   link, or whether data must be wrapped in the chip's own `AT+DATA:` (which the help calls LE,
   not SPP).
2. Positions 7–11 of the board's `AT+DATA` command.
3. The 99-byte ceiling from the two-digit decimal length: a 332-byte AX.25 frame needs fragmenting
   across the 20 queue slots.
4. Whether a data link can be up at all while the chip runs AGHF firmware and the radio believes it
   is doing headset duty.

Worth knowing before chasing it: the problem that motivated this — RF off the radio crashing the
USB link — turned out to be cable-dependent (a different USB adapter fixed it), and the `tnc` mod
now recovers from a dropped link by itself (`usb_watchdog`). PTT from the host does not need the
button either: `radio.py key 0x18` / `0x19` drive `ptt_press`/`ptt_release` over the debug channel,
and `tools/txaudio.py` already streams audio from the PC and keys the radio (`docs/tx_audio.md`).

## Audio available to the MCU

- ADC1 runs a continuous scan of ch10 (PC0 RX audio), ch11 (PC1 battery) and ch12 (PC2), DMA
  circular into 0x20001048. `adc_pc0_rx_audio` always holds a fresh 12-bit sample. The scan rate
  is far above audio rate.
- TIM6 (timer clock assumed 120 MHz, rate = clock / ((psc + 1)(period + 1)),
  `tim6_set_rate(period, psc)`) drives the software decoders through `tim6_audio_mode`: 1 tone
  sampling, 2 9.02 kHz 8-bit capture (period 0x33F1), 3 zero-crossing periods. Mode 0 is idle.
  `tim6_init` (boot) enables the update IRQ and NVIC, then stops the timer.
- **TIM6 lifecycle:** `rf_cmd_apply_lo` (every RX re-entry: channel/VFO change, after TX) calls
  `sigdec_select_for_channel`, which starts the decoder the channel asks for (rec +0x1A high nibble)
  or stops TIM6 and sets mode 0. TX (`rf_cmd_apply_hi`, `rf_tx_aprs_afsk`) stops it as well and sets
  `rf_tx_active` (0x200001B1); the ISR does nothing while that is set. So anything that uses TIM6
  must be restarted after every retune and TX, and it can't run on channels with 2-tone, 5-tone or
  DTMF decoding.

## Recording real bursts (capture firmware)

Test packets only come from other stations, on their schedule, so the recorder runs unattended
and every burst it catches becomes a reusable test vector.

- The `capture` mod (`patches/mods/capture/`, build with `patches/modbuild.py capture`; see
  `docs/mods.md`) is a development tool, either/or with the coming APRS RX mod (both take the TIM6
  mode dispatch). In `TIM6_IRQHandler` the mode-3 branch now calls `cap_tim6(mode)` in the mod area,
  which tail-calls the stock zero-cross handler for mode 3 and records in mode 4. Mode 4 stores
  ADC>>4 at 9.6 kHz into a ring in the mod's RAM slice (16-byte header + 10416 samples ≈ 1.09 s; the
  host finds it through the mod table). The squelch opening (`ana_sq_open`) triggers a capture: it keeps about
  200 ms from before the trigger, then records until the ring is full or 50 ms after the squelch
  closes, and freezes.
- `scripts/aprscapctl start|stop|status|tail` runs `tools/aprscap.py`. That script arms the
  capture over the debug channel (poke mode 4, call `tim6_set_rate` and `TIM_Cmd`), re-arms it
  after each retune or TX, and saves each burst to `out/aprscap/YYYYMMDD/cap_*.wav` with a `.json`
  sidecar (RX frequency, pre-trigger length, truncation, measured sample rate, decoded frames). It
  holds the radio port while it runs.
- `tools/afsk1200.py FILE.wav…` is the reference decoder (pure Python, integer-friendly; the model
  for the MCU version). `--selftest` modulates frames at several rates, noise levels and tone tilts.
- Operating notes: listen on the APRS frequency (A/B dual watch off, so the radio doesn't keep
  retuning), set the squelch so noise alone doesn't open it, and use a channel without 2-tone,
  5-tone or DTMF decoding.

### What the captures show
- TIM6 clock is 120 MHz: period 12499 gives a measured 9600 Hz.
- PC0 audio decodes as-is with `afsk1200.py`; the first burst on 144.390 was a digipeated Mic-E packet.
- Level: DC bias ≈ 86/255 of the 8-bit range (≈ 1.1 V), swing up to ≈ 172 (≈ 2.2 V). A strong
  packet clipped ~4.5 % of samples at 0 (asymmetric clipping adds 2400 Hz, next to the 2200 Hz
  space tone). Still unknown: whether the volume knob scales PC0, and how often clipping costs a
  decode.
- Dual watch (`radio_settings[0x2D]`, toggled by `key_sub_ch_toggle`, the PF function "Sub Ch
  Hide") retunes every ~120 ms and resets TIM6 each time: the recorder (and a future demod) needs it
  off. Calling `key_sub_ch_toggle` over the debug channel from the standby screen works and saves
  the setting.
- The volume knob doesn't change PC0 (same bias and level in every capture): PC0 is before the
  volume control, so its clipping is fixed by the hardware.
- Dual watch with APRS RX: `dualwatch_signal_check` (p14 loop, 10 ms) locks the radio on a side
  after 2 consecutive hits of RSSI ≥ threshold (0x20009F3A VHF / 0x20009F24 UHF) plus the AT1846S
  reg 0x1C bit 0. The dwell is ~120 ms per side, so up to ~140–160 ms of a packet's preamble can be
  lost. Local stations send ~240–550 ms of flags, so packets survive if the demod restarts on every
  switch to the APRS channel (hook `sigdec_select_for_channel`). A host-armed recorder is too slow
  for that, so record with dual watch off.

## The aprs_rx mod (MCU APRS receive)

`patches/modbuild.py aprs_rx` → `out/D878UV_V4.00_base+aprs_rx/`. Either/or with `capture`.

**Using it on the radio:** the APRS menus are visible now. In Chan Set, turn **APRS Receive** on for
the channel or VFO on 144.390 (analog). Received packets then go through the stock stack: the
receive popup, the **Ana APRS Info** inbox (APRS menu), the Info Filter, and message handling.
**A message addressed to your own callsign makes the radio transmit an ack** (stock behaviour).
Dual watch works: the demod restarts every time the radio switches to the APRS channel.

**How it works** (`patches/mods/aprs_rx/aprs_rx.c`):
- TIM6 mode 5 at 9600 Hz: DC block → 1200/2200 Hz correlators over one bit (8 samples) → 4 slicers
  with space-tone gains 0.5/0.7/1.0/1.4 (picked on recorded bursts: de-emphasis tilt varies by
  station) → DPLL → NRZI → HDLC → CRC (X.25 residue 0xF0B8). One pending frame buffer; the same
  FCS within 2 s from another slicer is a duplicate.
- `aprs_sigdec` wraps both `sigdec_select_for_channel` calls in `rf_cmd_apply_lo`: if TIM6 is left
  idle and the channel is analog with APRS Receive on, it starts mode 5.
- `aprs_p14` wraps the p14 call to `aprs_rx_frame_process`. It copies the pending frame into
  `aprs_rx_frame` in the board's layout (`+APRS:~` body FCS `~`, `aprs_rx_frame_len` = body + 6)
  under the stock conditions (APRS Receive, analog, no TX holdoff, `ana_rx_audio_open`), then runs
  the parser. With a CTCSS/DCS squelch, packets from stations without the tone are dropped, as
  stock.
- `aprs_fcs` wraps the parser's `ax25_fcs_check`: frames from the mod are already verified, and
  the stock check would reject any frame with 0x7E in its info field.
- `bt_board_probe` starts with `aprs_board_present = 1`, so the menus are visible.
- Frames longer than 191 bytes (body + FCS) are dropped: the stock UART path never delivers more,
  and `aprs_rx_frame_len` is a byte.
- The RAM slice isn't cleared at boot. A marker word at its end shows the state is initialised;
  until then nothing is handed to the parser.

**Verification:** the builder's test plays synthetic AFSK (including 0x7E in the info and
de-emphasis tilt) through the real hook site and checks what reaches the parser.
`patches/mods/aprs_rx/replay.py` runs the built image over every recorded burst in `out/aprscap/`
and compares the result with `tools/afsk1200.py`. The worst case is about 1000 instructions in one
interrupt (a frame completing).

## The tnc mod (KISS TNC on the USB port)

`patches/modbuild.py tnc …` (use it instead of `aprs_rx`). `tnc.c` `#include`s `aprs_rx.c`, so it
has the same demodulator and hooks and does everything aprs_rx does. It uses aprs_rx's two override
points: `APRS_DEMOD_ON()` (when the demod runs) and `APRS_ON_FRAME()` (every CRC-checked frame).
It also raises the demod's frame limit to full AX.25 (330 body bytes). Frames over the stock
191-byte limit go only to the host. Using it: `docs/features.md` "KISS TNC".

**Mode.** The main menu gets a last row, "TNC Mode: Off/On"; Enter toggles it, and so does
`kiss.py on`. Both just post a request; task p3 does the work (`tnc_mode_apply`).
- **Entering** turns dual watch off (`radio_settings[0x2D]`) and clears the main channel's mode bits
  (`cur_chan_rec[8]` [1:0]: 0 analog, 1 digital, 2/3 mixed). It does this in RAM, so a DMR channel
  becomes analog on its own frequency.
- **Leaving** puts both back. The mode bits are restored only if the main channel's fingerprint
  still matches; if you switched channels meanwhile, the new one is left alone. Leaving also calls
  `settings_save_nand` and `chan_rec_save_current`, in case a save during TNC mode stored the
  analog copy.
- **Persistence:** the mode and the originals live in settings bytes 0x54–0x56 (below). The stock
  settings save stores them with everything else, so TNC mode survives a power cycle.
- **At boot:** 1 s into p3 the mode is re-applied. Dual watch is already stored off, and the
  channel, which reloads from NAND with its own mode, is made analog again.
- **Warm resets** (`flash.py`'s reset, for one) keep RAM, so mod state survives them.
  `OSTime` going backwards marks the reboot.
- Every mode change ends with `sides_reload_freqs` + `chan_apply` + `rf_cmd_post(1)`, so
  `aprs_sigdec` re-decides whether the demod runs. While TNC mode is on, the demod runs on every
  analog channel.
- **Status row:** `tnc_status_bar` wraps `paint_standby`'s `status_bar_paint` call (0x0803F8D8).
  While on, it draws a red "TNC" in the row's free gap (x 88–111, between the encryption icon slot
  and the timeslot text, which is digital-only); it erases the gap once after leaving.
- The row: `menu_L1_show`'s `menu_top_hide_count` call returns one more row and points
  `list_items` at a RAM copy of the 12 items plus our label. The stock visible→ID map
  (`menu_top_vis_to_id`) sends the row after the last visible one to logical ID 12 whatever is
  hidden, so the copy puts the label at 12.
- `menu_L1_enter`'s `menu_goto_node(7, 1)` toggles instead when the cursor is on that row, then
  posts the in-place redraw event 0x607E5.
- The icon: icons are 16×16 RGB565 images in SPI flash at 0x1A0000 + 0x200·slot (+0x2000 for the
  selected row), stored column-major. They have black (0x0000) or blue (0x0254) backgrounds built
  in. ID 12 lands on slot 11 (12 when `menu_icon_shift` is set), and that slot is erased flash.
  `tnc_icon` wraps the renderer's two top-menu `menu_icon_row` calls: after the stock draw, it
  paints its own 16×16 image over that slot, using the same LCD bus sequence as `lcd_blit_spi16`.

**Spare settings bytes (for any mod).** `radio_settings` 0x00–0xEF is the part
`settings_save_nand` writes to NAND 0x2500000 (A/B pair) and the boot code reloads. A few of its bytes
are referenced by no firmware code, are blank in the CPS map
(`docs/ref/anytone-flash-tools/at-d878uv_memory.md`) and read 0 on a configured radio:
- **0x54–0x56: taken by tnc.** 0x54 = flags (0x80 set, 0x01 on, 0x02 dual watch saved, 0x04 mode
  saved, bits 4:3 = mode); 0x55 = original dual watch; 0x56 = channel fingerprint.
- **Still free:** 0x3D, 0x40, 0x6A–0x6D.

To use one: set the byte, then call `settings_save_nand()`. Don't use 0x58–0x70 or 0x71–0xAD:
they're used (VFO scan limits, CPS fields) even where no code names them as bytes. A codeplug write
from CPS may rewrite these bytes. A free NAND block pair would have needed a full codeplug map: the
talk-group list alone fills 0x2680000–0x28FFFFF (1000 entries per pair, 10 pairs), SMS fills
0x1680000–0x2440000, and contacts can grow to 0x76FFFFF.

**USB.** The debug channel answers exact D0/D1/D2 packets first. Every other OUT packet reaches
`usb_pc_link_step`, which re-arms EP3 and then dispatches; the mod's hook replaces that re-arm.
- In TNC mode the hook takes the packet as KISS and zeroes `usb_rx_pending_len`, so there's no
  CPS dispatch.
- It re-arms only once the decoder has room. While a frame waits for the channel, the rest of the
  packet stays in `pc_buf` unarmed and the host is held off by NAKs. That's flow control for free.
  `usb_rx_done` stays 1, so the stock code calls the hook again every loop and the backlog drains
  as soon as the frame is sent.
- Output to the host goes from task p3 (`tnc_p3`, in place of its `radio_quiesce_for_pc` call,
  every 10 ms) in packets of at most 63 bytes. `usb_ep_tx_start` copies a packet that size
  straight into the USB buffer and needs no zero-length packet, so a debug reply can't corrupt the
  next one. Before each packet it waits for `usb_tx_done`, for up to 200 ms.
- KISS commands:

  | Command | Handling |
  |---|---|
  | 0 data | frame to transmit |
  | 1 TXDELAY | preamble flags = TXDELAY·10 ms / 6.67 ms; restored after the frame |
  | 2 P, 3 SlotTime | used for CSMA |
  | 6 SetHardware "EXIT" | leaves TNC mode |
  | everything else, including 0xFF | ignored |

  Port nibbles are ignored.

**TX path** (stock APRS AFSK, reused):
### Setting the frequency from the host

KISS SetHardware (cmd 6) with payload `FREQ<digits>`, digits in 10 Hz units as the firmware counts
frequency everywhere: `C0 06 "FREQ14439000" C0` for 144.390 MHz. `tools/kiss.py freq 144.390` sends
it. `set_freq` writes the record's RX frequency with `freq_10hz_to_bcd`, **zeroes the offset at +4**
so the side is simplex, then runs the stock retune (`sides_reload_freqs`, `chan_apply`,
`app_event_post(0x7FFFFFFF)`) -- the keypad's own recipe, RAM only, no NAND wear.

Zeroing the offset is the point as much as the frequency is: it makes `tx_freq_a == rx_freq_a`, so
the commonest reason the TX gate refuses (a channel programmed with a repeater offset) goes away.
With the offset at 0 its sign bits in +8 do not matter either.

Refused, silently, when:
- the main side is **not in VFO mode** -- on a memory channel this would be editing that channel's
  record, and a later `chan_rec_save_current` would commit it to NAND. Changing someone's codeplug
  from a packet command is not acceptable, so it declines instead;
- the radio is transmitting (`rf_tx_active`) or the TX machine is not idle;
- the payload is empty, over 9 digits, has a non-digit, or is outside 100-600 MHz.

What it does **not** bypass: `sides_reload_freqs` runs `freq_clamp_to_region`, so the region's band
plan still clamps the result -- this cannot reach a frequency the radio would refuse from the
keypad. TX Prohibit lives at record +9 and is untouched, so that gate applies as before.

1. The TX state machine (in `tnc_p3`) waits for `rf_tx_active`, `sig_seq_state` and `ana_sq_open`
   to clear, then for p-persistence.
2. It checks the main side: `cur_chan_rec[8] & 3` must be 0 (pure analog), `cur_chan_rec[9] & 0x60`
   must be 0 (**TX Prohibit off** — Chan Set field 0x12, record +9 [6:5], 0 = Off / 1 = On) and
   `tx_freq_a` must equal `rx_freq_a`. The `_a` variables are the main side, the `_b` ones the sub
   side. Anything else increments the TX drop counter and never keys.

   The TX Prohibit check matters more than it looks: **the stock APRS TX path the mod borrows does
   not test it**, so without this the TNC would happily key a channel the user had explicitly
   marked transmit-inhibited — seen on real hardware before it was added. Any non-zero value in
   those two bits refuses, because failing safe is the only acceptable direction.
3. It sets `aprs_tx_freq_10hz` to `tx_freq_a` and `aprs_tx_restore_after` to 1, then calls
   `rf_cmd_post(0x16)`.
4. `rf_cmd_apply_hi` → `rf_tx_aprs_afsk` (keys up on `aprs_tx_freq_10hz` with the APRS tone and
   bandwidth settings) → `afsk_tx_arm` → `aprs_tx_frame_prepare`. The hook there (`tnc_prepare`)
   writes 7E + frame + FCS + 7E into `aprs_tx_frame` instead of calling `aprs_build_tx_frame`.
5. `aprs_tx_freq_10hz` and the preamble are restored when `sig_seq_state` returns to 0.
6. Timeouts drop the frame if the rf task never builds it (3 s) or the AFSK end never shows (30 s).

The bit pump (`afsk_next_bit` then `afsk_bit_advance`, from `DMA1_Channel7_IRQHandler`) bit-stuffs
everything except the first and last byte. It resets its ones-count on a zero in
`afsk_bit_advance`, not in `afsk_next_bit`, so emulating `afsk_next_bit` alone shows false
stuffing. The pump destroys `aprs_tx_frame` while sending.

**Verification:**
- The builder test plays AFSK through the TIM6 hook and checks the KISS bytes that go out,
  including escapes and a 300-byte frame.
- It feeds KISS split across 64-byte packets through the arm hook, and checks flow control,
  CSMA, the TX frequency and the TXDELAY preamble.
- It runs the stock `aprs_tx_frame_prepare` with the hook, then the stock bit pump, then an HDLC
  decode, and compares the result with frame + FCS.
- It checks that offset and digital channels are refused.
- Mode: a digital channel with dual watch on goes analog with dual watch off, and the originals are
  saved. EXIT restores both. TNC mode is restored after a warm reset and after a power cycle. A
  channel switched in between is left alone. It also checks the status-row label.
- It runs the real `menu_top_hide_count`/`menu_top_vis_to_id` for analog/digital and with and
  without a BT board.
- It compares the icon pixels and checks EXIT.

On the air (2-hop digipeat heard back) via `tools/kiss.py`.

## Open questions
- What "On(Mute)" changes (likely mutes the speaker while a frame is received).
- Which modules answer `+APRS:` — **answered for the D878UVII: the BHT board, `APRS_REC`** (see
  above). Whether the binary-protocol module (`bt_probe`, 9600 baud) is a different part is still
  open, and `bt_probe` is one of only two BT functions that do not map UV→UVII.
- Positions 7–11 of the board's `AT+DATA` command, and what `AT+WIDE=` sets.
- Whether the B707 bridges its UART to SPP transparently, or only carries data via `AT+DATA:` (LE).
