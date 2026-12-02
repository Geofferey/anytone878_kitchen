# SCT3258 / CT3258 host packet interface — driver spec

Spec for writing an MCU-side driver for the SICOMM CT3258 (SCT3258TD) DMR/dPMR baseband used
in the AnyTone D868UV/D878UV. Sources, by authority:

1. **Vendor doc** *Packet Interface of CT3258* v1.0 (2015-01-14, 126 pp.) — primary. Not committed (copyright):
   `scripts/fetch_refs.sh` puts it at `docs/ref/CT3258_Packet_Interface.pdf` + `docs/ref/sct3258_packet_interface.txt`.
   Section numbers below (§1.2.x) refer to it; it has full bit tables for everything summarised here.
2. **Vendor traffic** — the test scripts in `examples/scripts/` + the `CommandArray*.xml` template sets in
   `examples/command-arrays/` (1705 packets; byte-identical `__N` copies removed). Used to verify the doc and to fill gaps; `tools/buildmap.py` checks every packet
   against the field table and writes `opcode_evidence.md` (every observed instance with its source).
3. `examples/CommandFormatList.txt` — an **older** vendor list. Obsolete. Its 0x20–0x22 numbering is wrong
   for this firmware; use it only for the dPMR fields the 2015 doc dropped (0x40–0x4F, 0x58–0x5E).

Where doc and traffic disagree, traffic wins (it is what this firmware answers to); see *Errata*.

## 1. Transport and boot

- Physical: HPI, **16-bit, low byte first** per the doc, Intel/Motorola mode strapped on PIO1. The D878UV
  drives it as an 8-bit bus with 16-bit words MSB first, so bytes go out in packet order. The packet format is
  the same on the serial port. The vendor PC tool reaches it through a CH341 USB-UART.
- After reset the host must push **exactly 1024 words** of boot loader over HPI. The boot loader then
  loads the application from the chip's embedded flash. **There are two boot loaders, DMR and dPMR**,
  and the one loaded fixes the mode: in DMR mode TYPE-3 (dPMR) packets are rejected, and in dPMR mode
  TYPE-5 (DMR) packets are rejected.
- Flash programming uses TYPE 4 packets (§5). The 0x61 header may be omitted for TYPE 4
  (the `BOOT_*` templates do this); the boot loader matches on the field code.

## 2. Frame

```
84 A9 61 | LEN_hi LEN_lo | TYPE | FIELD(0) … FIELD(n-1) | [2F PARITY] | [00 pad]
```
- `LEN` = byte count of all fields (+2 if the parity field is present). It excludes the 6 header bytes
  and the pad.
- **Pad rule:** if the whole packet is an odd number of bytes, append one `00` that LEN does not count
  (HPI is 16-bit). This accounts for every "LEN off by one" case in the vendor scripts (for example
  `… 00 03 00 6D 01 C1 00`).
- A field = `FID` + data. Its length is fixed per FID (table below) or embedded in the data.
  **Several fields may share one packet** (e.g. `00 | 20 12 | 19 01` = CALL_START + CARRIER_READY;
  RX report `30 | 77 0D | 43 …` = DMR_CC + DIGC_DATA_FRAME). FIDs form **one global namespace**;
  TYPE only routes them.
- Parity (off at reset, enabled by PARITY_ENABLE 0x16): trailer field `2F xx`, where xx = XOR of every
  byte after the start bytes, excluding xx itself. A bad packet is answered with `17 03` and dropped.

## 3. TYPE byte

| bit | meaning |
|-----|---------|
| 7 | AMBE bypass: payload goes to the external AMBE vocoder (e.g. `80 30` = AMBE PRODID query) |
| 6 | Codec bypass: bytes after TYPE are sent raw over I²C to the codec (§6) |
| 5 | 0 = write, 1 = read (chip reports the field) |
| 4 | 0 = near end (ours), 1 = far end (received over the air) |
| 3:0 | 0 control · 3 dPMR · 4 program · 5 DMR · **6 NXDN/DCR (observed only, §7)** · others reserved |

Values seen on the wire:

| TYPE | Use |
|------|-----|
| `00` | control write |
| `03` / `05` | dPMR / DMR write |
| `20` / `23` / `25` | read request, or read response (near end) |
| `33` / `35` | read far-end (RFAR) |
| `30` | unsolicited chip report: received-call fields, events |
| `20` | also: chip ACK frames (`20 43` data frame accepted, `20 17 xx` ACK_MESSAGE) |
| `40` | codec bypass |
| `80` | AMBE bypass |

## 4. Responses, ACKs, timing

- Every packet gets exactly one response. For a write, the response echoes the TYPE and the **last**
  field's FID followed by `00` (`84 A9 61 00 02 05 79 00`). The MCU never ACKs a response.
- A response is due within **40 ms**; resend if none arrives. Slow commands:

  | Command | Response time |
  |---------|---------------|
  | VOCODER_SEL | 1–3 s |
  | CODEC_SELECT | 1 s |
  | CHAN_D, DIGC_DATA_FRAME | 80 ms (the first DATA_FRAME also waits out header + preamble + silence) |
  | `17 0A` after the end of a transmission | about 400 ms; wait for it before the next step |

- `DIGC_DATA_FRAME` writes are acknowledged with `20 43` (LEN 1, no status byte).
- **ACK_MESSAGE `17 cc`** (§1.2.12):

  | code | meaning | code | meaning |
  |------|---------|------|---------|
  | 0 | ok | 8 | SLD request timeout |
  | 1 | reset done, ready | 9 | TCH request timeout |
  | 2 | field too long | **10** | **far-end message completely sent** (not an error) |
  | 3 | parity error | 11 | called/own ID error |
  | 4 | unknown command | 12 | chip not activated |
  | 5 | LEN ≠ field length | 13 | unsupported feature |
  | 6 | field processing error | 14 | function not loaded |
  | 7 | I²C write error | 15 | odd-byte error |

## 5. Field table

Len = total field length **including** the FID byte (doc convention); `var` = encoded in the data.
TYPE seen / Obs = from vendor traffic (`Obs` = distinct observed instances; ⚠ = traffic length differs
from Len — see *Errata*). Access: W write-only, R query-only, RW readable, RWF readable near + far,
IND chip→MCU report. Multi-byte values are MSB-first; gains "Q.11" are u16 with 2048 = 0 dB.
Table regenerated by `tools/buildmap.py` — edit `FIELDS` there, not here.

<!-- GENERATED:fields -->
| FID | Name | TYPE (doc) | TYPE seen | Len | Access | Layout (data bytes after FID) | Obs |
|-----|------|-----------|-----------|-----|--------|-------------------------------|-----|
| 01 | CHAN_D | 0 | — | var | W | [n][n bytes AMBE+2 bits; 36 B / 80 ms] (dPMR only) | 0 |
| 02 | VOCODER_CMODE | 0 | 00 | 2 | W | bits {AMBE_COMP,0,0,0,NS,0,TD,AGC}; dflt 0x08 | 5 |
| 05 | AFC_CONFIG | 0 | — | 3 | RW | W:[s8 mixer offset Hz][rsvd]  R-req:[tc]  R-resp:[s8 offset Hz][rsvd]  (SCT3700 only) | 0 |
| 06 | COMPANDER_CONFIG | 0 | — | 8 | W | [interval u8 (24k samples)][tx_ref u16][rx_ref u16][alpha u16] | 0 |
| 08 | VOCODE_TONE | 0 | 00 | var | RW | [cfg: b2 freq-present, b1 far, b0 on][tone 0x05-0x7A=n*31.25Hz, 0x80-0xA3 DTMF/KNOX/call-progress][amp s8 dB]([freq u16]) | 3 |
| 0A | ANALOG_FEATURE | 0 | — | 3 | W | u16: b0 DTMF det, b1 DTMF after de-emph, b2 MSK, b3 compander (analog vocoder only) | 0 |
| 10 | VOCODER_SEL | 0 | 00,20 | 2 | W | 4=AMBE+2, 16=analog. Loads from flash: 1-3 s response | 13 |
| 12 | VOCODER_INI | 0 | 00 | 2 | W | [0] | 3 |
| 14 | CHIP_RESET | 0 | 00 | 1 | W | soft restart (=NMI), firmware not reloaded | 4 |
| 15 | CHIP_LOWPWR | 0 | 00 | 2 | W | b5 pd ext vocoder, b4 pd codec, b3:0 mode 0 normal/3 periph off/4 idle/5 sleep(wake INT0)/6 halt(wake NMI) | 5 |
| 16 | PARITY_ENABLE | 0 | 00 | 2 | W | 0/1; must be the only field in its packet | 2 |
| 17 | ACK_MESSAGE | 0 | 00,03,20,33 | 2 | IND | [code] see ACK codes; 0x0A = far-end send complete (not an error) | 16 |
| 18 | WORK_MODE | 0 | 00 | 4 | RW | [mode: b7 2pt-mod off, b6 3700 cal loop, b3:0 0 idle/1 rx/2 tx/3 duplex][modem loop<<4 ¦ audio loop][debug] | 176 |
| 19 | CARRIER_READY | 0 | 00,03 | 2 | W | b2 mute on ID/CTCSS mismatch; b1:0 0 lost / 1 ready / 2 ready+inverted demod | 120 |
| 1A | PROCESS_MODE | 0 | 00,20 | 2 | W | 2 L2, 3 easy (L3), 0x80 analog, 0x83 auto analog/dPMR; 0x82 seen in traffic | 96 |
| 1B | NEW_EVENT | 0 | 30 | 2 | IND | [event] 4 data sync, 5 voice sync, 8 sync lost, 12/13 carrier det/lost, 14 unsupported, 15 wrong vocoder | 5 |
| 1C | DEMOD_GAIN | 0 | 00,20 | 3 | RW | u16 Q.11 (2048 = 0 dB); 0 = auto | 40 |
| 1D | REPORT_FIELD | 0 | 00,20 | 2 ⚠ | W | mask; DMR: b7 NEW_EVENT, b6 DMR_FLC, b5 CSBK, b0 SLOT_TYPE/EMB; dflt 0x70 | 46 |
| 1E | BER_REPORT | 0 | 23 | 2 | RW | req:[dur s, 0=all]  resp:[valid][secs u16][errors u32][ppm u32] (12 B incl FID) | 12 |
| 1F | ANALOG_TONE | 0 | 00 | 18 | W | [ctrl: b7 to MOD port, b6:0 repeats 0 stop/127 inf][f11 f12 f21 f22 u16 Hz][a11..a22 u8 Q.6][len1 len2 u16 ms] | 9 |
| 20 | CALL_START | 0 | 00 | 2 | W | [M2:0 V1:0 F1:0 EP] (dPMR easy mode); analog uses 0x12 in traffic | 37 |
| 21 | CALL_STOP | 0 | 00,05 | 1 | W | ends dPMR/analog/DMR-easy call; chip sends 17 0A when done | 23 |
| 22 | CONNECT | 0 | 00 | 2 | W | [MVFE] dPMR, HT=1 | 4 |
| 23 | DISCONNECT | 0 | 00 | 2 | W | [MVFE] dPMR, HT=2 | 4 |
| 24 | DPMR_ACK | 0 | 00 | 2 | W | [MVFE] dPMR, HT=3 | 4 |
| 25 | SYSTEM_INFO | 0 | 00 | 2 | W | [MVFE] dPMR, HT unchanged | 4 |
| 26 | ANALOG_SUBAUDIO | 0 | 00,30 | var | RW | [cfg: b7 DCS, b6 ext set, b5 neg pol, b4 blind, b3 auto-pol, b2:1 tail, b0 FOUND][code 1-108 ¦ 255 arbitrary]([u16 0.1Hz or DCS hex][a1 u16][a2 u16]) | 48 |
| 27 | CALL_MATCH | 0 | 30 | 2 | IND | b7:4 group#, b3 CC mismatch, b2 reason, b1 group call, b0 called-ID mismatch | 4 |
| 28 | ADDRESSING_MODE | 3 | 03,23 | 2 | W | b3:1 dial-mask len, b0 configured (BCD) addressing (dPMR) | 36 |
| 29 | GROUP_ID | 3 | 03,23 | 5 | RW | dPMR: 7 BCD + group# nibble (4 B). DMR_GROUP_ID shares 0x29 per section 1.2.40 (5 B data) | 9 |
| 2A | SCRAMBLER_SEED | 0 | 00,20 | var | RW | [type 0 off / 1 32-bit (dPMR) / 4 16-bit][seed 0/4/2 B]; types 2,3 (8/24 B) only in templates | 14 |
| 2B | MODEL_SEL | ? | 00 | 2 | W | undocumented; MODEL_VAR 0x10/0x30/0x50 by HW variant | 3 |
| 2C | MOD_GAIN | 0 | 00,20 | 3 | RW | u16 Q.11 (2048 = 0 dB) | 13 |
| 2D | CODEC_SELECT | 0 | 03 | 2 | W | 1 TLV320AIC3204, 2 WM8758B, 3 ES8338; 0x31 seen for SCT3700 variants. ~1 s response | 12 |
| 2E | SET_I2C_ADDRESS | 0 | 03 | 2 | W | 8-bit codec write address, dflt 0x34 (WM8758) | 6 |
| 2F | SYNC_MISS_COUNT | 0 | 00,03 | 2 | W | 0-254 misses before NEW_EVENT 8; 255 never (dflt) | 11 |
| 30 | Q_PRO_STR | 0 | 20,23 | 1 | R | resp:[n][ascii] e.g. 'CT3258F' | 11 |
| 31 | Q_HW_VER | 0 | 23 | 1 | R | resp:[n][ascii] | 6 |
| 32 | Q_SW_VER | 0 | 23 | 1 | R | resp:[n][ascii] e.g. 'V2.01.01PF' | 11 |
| 33 | Q_CID_SN | 0 | 23 | 1 | R | resp:[customer 3 B BCD][serial 5 B BCD] | 4 |
| 36 | DMR_GROUP_ID | 5 | — | 6 | RW | 8 BCD + group# (table says 0x36, section says 0x29 - unverified) | 0 |
| 39 | DC_OFFSET | 0 | 00 | 13 | RW | [adcL adcR dacL dacR s16][dac gainL gainR u16 Q.11]; R(3700): req [tc] resp [dcL dcR ampL ampR u16][IQ energy u32][ratio u8] | 9 |
| 3C | ANALOG_CONFIG | 0 | 00 | 12 | W | [mode bits][tx pre-limiter Q.11][tx post Q.12][CTCSS Q.12][DCS Q.12][rx vol Q.11] | 5 |
| 3D | CTC_PARAM | 0 | 00,20 | 23 ⚠ | W | CTCSS thresholds + 55 Hz tail cfg (doc). Templates use 0x3D as VOX_ENERGY [u16] - conflict | 7 |
| 3E | VOCODER_IO_SET | 0 | — | 2 | W | b6 mod-in MCU, b5:4 enc-out, b3 dec-in MCU, b2 demod-out MCU (dPMR record/playback) | 0 |
| 3F | READ_MEM | ? | 20 | var | R | undocumented; template 20 3F 53 1E | 1 |
| 40 | DPMR_CCH | 3 | 03,23,33 | 11 | RWF | old doc: [frame# 0-3][9 B CCH] | 10 |
| 41 | MODOUT_CONFIG | 0 | 05,33 | 6 | W | [s8 LOR-vs-LOL delay, 10.4 us steps, +-40][4 rsvd] | 5 |
| 42 | IQCOMP_COEF | 0 | — | 10 | RW | [mode b6 rx-cal b2 tx-cal][rx amp][rx phi][tx amp][tx phi] u16 Q.14 (SCT3700) | 0 |
| 43 | DIGC_DATA_FRAME | 0,3,5 | 00,03,05,20,23,30,33 | var | RWF | [prop][n][n bytes]. DMR prop: b4 voice burst, b3:0 data type; dPMR prop: b7 valid, b6 last, b5 FEC err, b3:0 type | 74 |
| 44 | DPMR_CCH_UE | 3 | 03,23,33 | 8 | RWF | old doc: [frame#][6 B] | 7 |
| 46 | DPMR_PREAMBLE_LENGTH | 0,3 | 00,20 | 3 | W | [extra preamble x20 ms][silence x20 ms] | 12 |
| 47 | DPMR_CALL_OPTION | 3 | 00,05,06 | 6 ⚠ | W | [b7 slot timing, b6 SQ, b5 IQ-rx, b4 RF ctl, b3:0 PS headers][b7 IQ-tx, b6 wrong-vocoder rpt, b5:0 voice delay x40ms][b7 rpt 1B09/1B0A][2 rsvd]. Also NXDN option under TYPE 6 | 12 |
| 48 | DPMR_HI | 3 | 03,23,33 | 16 | RWF | old doc: 120-bit header info | 6 |
| 49 | DPMR_HI_UE | 3 | 03,23,33 | 10 | RWF | old doc: 72-bit un-encoded HI | 5 |
| 4A | DPMR_END | 3 | 03,23,33 | 6 | RWF | old doc: 72-bit END | 4 |
| 4B | DPMR_END_UE | 3 | 03,23,30,33 | 4 | RWF | [ET2 ARQ2 WAIT4][STATUS5 000][0] | 19 |
| 4C | DIGC_FS1 | 3 | 03,23 | 7 | RWF | 6 B pattern; with WORK_MODE debug 2 = 4FSK test pattern (DMR too) | 36 |
| 4D | DPMR_FS2 | 3 | 03,23 | 4 | RWF | old doc | 2 |
| 4E | DPMR_FS3 | 3 | 03,23 | 4 | RWF | old doc | 2 |
| 4F | DPMR_FS4 | 3 | 03,23 | 7 | RWF | old doc | 2 |
| 50 | DIGC_CALLED_ID_BIN | 3,5 | 03,23,30,33 | 4 | RWF | u24 | 23 |
| 51 | DIGC_OWN_ID_BIN | 3,5 | 03,30 | 4 | RWF | u24 | 11 |
| 52 | DPMR_CALLED_ID_BCD | 3 | 03,23,30,33 | 5 | RWF | 7 BCD digits + pad nibble; 0xF = undialled | 19 |
| 53 | DPMR_OWN_ID_BCD | 3 | 03,30 | 5 | RWF | 7 BCD digits + pad nibble | 20 |
| 54 | DPMR_M_V_F_E | 3 | 03,23,30,33 | 2 | RWF | [M2:0 V1:0 F1:0 EP] | 24 |
| 55 | DPMR_PROTOCOL_OPTION | 3 | 00 | 2 | W | b7 TS102658, b6 NDR, b5 mode3, b4 maint rpt, b1 new all-call map, b0 12.5 kHz | 4 |
| 56 | DPMR_SLD | 3 | 03,20,23,30,33 | 4 | RWF | 18-bit slow data, left-aligned | 14 |
| 57 | DPMR_HT_CI_PM | 3 | 03,23,30,33 | 3 | RWF | [HT4 CI10:7][CI6:0 PM] | 19 |
| 58 | DPMR_ET | 3 | 03,23 | 2 | RWF | templates only | 5 |
| 59 | DPMR_HT | 3 | 03,23 | 2 | RWF | templates only | 4 |
| 5A | DPMR_CI | 3 | 03,23 | 3 | IND | [CI10:3][CI2:0 00000] | 6 |
| 5B | DPMR_STAT | 3 | 03,23,33 | 2 | RWF | old doc: 5-bit status | 8 |
| 5C | DPMR_CC | 3 | 03,23,30 | 4 | RWF | 24-bit dibit colour code | 31 |
| 5D | DPMR_ARQ | 3 | 03,23 | 2 | RWF | templates only | 7 |
| 5E | DPMR_WAIT | 3 | 03,23 | 2 | RWF | templates only | 7 |
| 5F | DPMR_SEND_SF | 3 | 00,03 | 1 | W | send superframe | 8 |
| 60 | DPMR_SEND_HEADER | 3 | 00,03 | 1 | W | send header frame | 11 |
| 61 | DPMR_SEND_END | 3 | 00,03 | 1 | W | send end frame | 6 |
| 62 | DPMR_SEND_AD | 3 | 00 | 2 | W | [MVFE] appended data (TS 102 658). Table says len 1, section shows 2 | 2 |
| 68 | DIGI_MIC_GAIN | 0 | — | 3 | W | u16 Q.11, digital mode only | 0 |
| 69 | DIGI_SPEAKER_GAIN | 0 | 00 | 3 | W | u16 Q.11, digital mode only | 3 |
| 6A | I2C_OPERATION | 0 | 00,20 | var | RW | W:[dev][reg][n][n bytes]  R-req:[dev][reg][n]  R-resp:[n bytes] | 5 |
| 6B | MISC_GAIN | 0 | 00 | 13 | W | [IQ tx][IQ rx][CTCSS/DCS rx][cal freq] u16 Q.11 [DC cfg b1 en b0 manual][3 rsvd] | 1 |
| 6C | SQ_LEVEL | 0 | 00,23 | 13 ⚠ | RW | W:[gain adj s8][ext LNA][forced RF gain][OOBE intv][OOBE hiD loD hiA loA u16]  R-resp:[NB+137][WB+137][OOBE u16][inband u16] | 9 |
| 6D | SPI_OPERATION | 0 | 00 | 3 | W | [reg][val] to SCT3700 | 50 |
| 6E | DMR_SLC | 5 | — | 5 | IND | 28-bit short LC (from BS) | 0 |
| 6F | DMR_CALL_SLOT | 5 | — | 2 | W | b7 tx call, b6 update TX timing from RX, b5? direct TDMA, b3:0 0 any/1/2/3 both(rx) | 0 |
| 70 | EQUALIZER_FILTER | 0 | 00 | 12 | W | [b5 TX, b4 en, b3:0 filter 1-3][a1 a2 b0 b1 b2 Q.14] biquad @24 kHz | 8 |
| 76 | DMR_FLC | 5 | — | 4 | RW | [PF REV FLCO6][FID][service options] | 0 |
| 77 | DMR_CC | 5 | 00,05,06,30 | 2 | RW | colour code 0-15. Under TYPE 6 = NXDN RAN/SR | 32 |
| 78 | DMR_CALL_START | 5 | 05 | 1 | W | easy mode / analog TX start (table says len 4; section+traffic say 1) | 4 |
| 79 | DMR_CALL_OPTION | 5 | 05 | 6 | W | [b7 random fill, b6 SQ, b5 IQ-rx, b4 RF ctl, b3 3700 slot TX, b2 RF_TIMING in rx, b1:0 0 BS/1 direct/2 direct+rev][b7 IQ-tx, b5:0 voice delay][b7:4 CACH verify, b3:0 LC hdr repeats][report-repeat mask][rsvd] | 16 |
| 7A | DMR_OFFSET | 5 | 03 | 5 ⚠ | W | [s16 offset x41.7us][u16 pulse length x41.7us] (table says 9) | 2 |
| 7B | DMR_SLOT_TYPE | 5 | — | 2 | IND | [CC4][data type4] | 0 |
| 7C | DMR_EMB | 5 | — | 2 | IND | [CC4][PI][LCSS2][rsvd] | 0 |
| 7D | DMR_CALLED_ID_BCD | 5 | 25,35 | 5 | RWF | 8 BCD digits, K1 in 0..1, max 16777016; 0xA = wildcard | 2 |
| 7E | DMR_OWN_ID_BCD | 5 | 05,25,35 | 5 | RWF | 8 BCD digits | 4 |
| 7F | DMR_SLOT_FOUND | 5 | 30 | 2 | IND | b7 BS sync, b6 verified, b5 inverted, b3 AT busy, b2 TC, b1:0 LCSS ¦ MS sync type | 3 |
| 90 | FLASH_HEAD | 0 | 00,23 | 7 | RW | user-flash ops, templates only | 2 |
| 91 | FLASH_DATA | 0 | 00 | var | W | templates only | 2 |
| 92 | FLASH_START | 3 | 03,23 | 3 | RW | templates only | 2 |
| 93 | FLASH_CTRL | 3 | 03 | 2 | W | 01 init / 00 end; templates only | 4 |
| 94 | FLASH_RW | 3 | 03,23 | var | RW | [addr hi][addr lo? 3 B][n] (+n data on write); templates only | 3 |
<!-- /GENERATED:fields -->

**Program packets (TYPE 4, separate FID space):** `80` PROGRAM_INSTRUCT, `81` PROGRAM_DATA,
`82` PROGRAM_START, `83` PROGRAM_MEMCFG. Payload `[FID][class A8 code / A7 data / A3 start / A5 memcfg]
[addr u16 LE][count u16 LE][data words]`. The vendor flasher selects code opcodes {80,88,8A,8C} or data
opcodes {81,89,8B,8D} by the hex record's section flag. The LEN values in the templates are inconsistent;
the boot loader keys on the field code.

### 5.1 Fields that matter most for a DMR driver

**WORK_MODE 0x18** `[mode][loop][debug]`

- `mode`: bits 3:0 = 0 idle / 1 RX / 2 TX / 3 duplex. Bit 7 disables two-point modulation. Bit 6 enables the SCT3700 calibration loop.
- `loop`: high nibble = modem loop, low nibble = audio loop.

  | value | modem loop (high nibble) | audio loop (low nibble) |
  |-------|--------------------------|-------------------------|
  | 1 | codec | codec |
  | 2 | 4FSK | decimator |
  | 3 | packet | vocoder |
  | 4 | FEC | FEC |
  | 5 | vocoder | packet |
  | 6 | decimator | 4FSK |

- `debug`:

  | value | effect |
  |-------|--------|
  | 0 | normal |
  | 1 | 1 kHz sine on MOD port |
  | 2 | FS1 4FSK pattern |
  | 5 | BER test |
  | 9 | 1031 Hz test tone instead of mic |
  | 10 | TX silence |
  | 11 | DMR BER (std 511) |
  | 14 | DMR/dPMR BER (511 with 1 % errors) |

- Traffic examples:
  - `02 00 0B` DMR BER transmit
  - `03 11 00` audio codec loopback
  - `03 03 00` audio vocoder loopback (doc §2.14; the template `ALOOP_VOCODER_LOOP 03 13 00` is stale)

**PROCESS_MODE 0x1A**

| value | mode |
|-------|------|
| 2 | Layer 2: chip does L1+L2; MCU does L3 via DIGC_DATA_FRAME (only mode with SCT3700) |
| 3 | Easy / L3: chip does call control and ID matching |
| 0x80 | analog |
| 0x83 | auto-detect analog/dPMR |
| 0x82 | used by `L2_Mixed_RevrInit` (DMR + analog auto-detect, by analogy; undocumented) |

**NEW_EVENT 0x1B** (report):

| event | DMR meaning | dPMR meaning |
|-------|-------------|--------------|
| 1 | data sync, FEC error | header, FEC error |
| 2 | — | END frame |
| 3 | — | CCH |
| 4 | data sync | header OK |
| 5 | voice sync | superframe OK |
| 6 / 7 | — | FS3 / FS4 |
| 8 | sync lost (= call lost) | sync lost |
| 9 / 10 | — | FS1 / FS2 pre-alert |
| 12 / 13 | carrier detected / lost (chip SQ) | carrier detected / lost |
| 14 | unsupported call | unsupported call |
| 15 | wrong vocoder | wrong vocoder |

**DIGC_DATA_FRAME 0x43** (DMR, TYPE 5) `[prop][len][payload]`

- `prop` bit 4: 1 = voice burst, 0 = data burst. Bits 3:0 = DMR data type (TS 102 361 slot type).
- Payload by data type:

  | data type | payload |
  |-----------|---------|
  | 0 PI header, 1 Voice LC header, 2 Terminator with LC, and any voice burst | Full LC, 9 B: `[PF R FLCO6][FID][SvcOpt][Dst u24][Src u24]` |
  | 3 CSBK, 4 MBC header | 10 B |
  | 5 MBC continuation | 12 B |
  | 6 data header | 10 B |
  | 7 rate ½ | 12 B |
  | 8 rate ¾ | 18 B |
  | 9 idle | 12 B |
  | 10 rate 1 | 24 B |

- The chip computes all CRCs; send them as 0.
- Example: `43 01 09 00 00 00 FF FF FF 00 00 01` = Voice LC header, group voice (FLCO 0), standard FID, Dst FFFFFF (all-call), Src 1.

**DMR_CALL_OPTION 0x79** `[o0][o1][o2][o3][rsvd]`. Values decoded from traffic:

| o0 | meaning | used for |
|----|---------|----------|
| `81` | random fill, direct mode without reverse channel | `L2_VoiceCall`, BER |
| `C1` | `81` plus chip-side SQ | the "3918 controlled RF" variant |
| `C0` | SQ, BS (repeater) mode | analog-receive init |
| `71` | SQ, IQ-RX, RF-control, direct | RDA1847 variants (VAR_SET) |
| `41 00 10 00 00` | SQ, CACH-verify count 1 | doc example |

o1 bit 7 = IQ transmit (`OPTION_VAR2=80` on SCT3700 boards).

**DMR_CALL_SLOT 0x6F** = 1 byte:

| bit(s) | meaning |
|--------|---------|
| 7 | TX (1) / RX (0) |
| 6 | take TX timing from RX |
| 3:0 | 0 any (MS-to-MS direct), 1 / 2 slot, 3 both (RX only) |

Examples: `81` = transmit on slot 1, `01` = receive slot 1. The doc's bit table also lists a "Direct TDMA"
flag and a reserved bit that collide on bit 3; unverified.

**DMR_SLOT_FOUND 0x7F** (report):

| bit(s) | meaning |
|--------|---------|
| 7 | BS sync |
| 6 | slot verified |
| 5 | slot numbers inverted |
| 3 | AT, inbound busy |
| 2 | TC, next outbound channel |
| 1:0 | LCSS (BS sync) or TDMA direct sync 1/2 (MS sync) |

The chip reports every CACH until o2 bits 7:4 good ones have been seen, then once with "verified" set.
If the slot then flipped, renumber the earlier reports (1↔2). Wait for "verified" and check AT before
transmitting through a repeater.

**CALL_MATCH 0x27** (easy mode report):

| bit(s) | meaning |
|--------|---------|
| 7:4 | matched group number |
| 3 | CC mismatch |
| 2 | reason |
| 1 | group call |
| 0 | called-ID mismatch |

`00` = individual call matched with CC ok. The colour code is not FEC-protected, so a CC mismatch on a
valid call can happen; poll again.

**SQ_LEVEL 0x6C**. Read with `20 6C` (LEN 1; the trailing `00` in vendor captures is the pad). Response `23 6C [NB][WB][OOBE u16][inband u16]`; RSSI dBm =
value − 137. On SCT3700/RDA1847 boards this is the RSSI meter. Write 13 B to set gain-adjust and SQ
thresholds (RX calibration procedure: §2.6 of the doc).

**SCRAMBLER_SEED 0x2A** is a 16-bit voice scrambler ("32-bit" = 16-bit seed + 16-bit vendor XOR mask).
It is not interoperable encryption. Leave it off on amateur bands, where obscuring meaning is prohibited
(e.g. FCC §97.113(a)(4)).

## 6. Codec bypass (TYPE 0x40) and audio routing

Set the I²C address first (`03 2E 34`, WM8758 = 0x34). The chip prefixes that address and writes the
payload bytes as-is; every write is answered `40 17 00`.

- **WM8758B** (CODEC_SELECT=2): payload = one register word, `[reg<<1 | d8][d7:0]`.
  Examples: WM-55 → `6F 40` = R55; WM-0 `00 00` = reset.
- **TLV320AIC3204** (CODEC_SELECT=1): payload = a sequence of `(reg, val)` pairs, where reg 0 is the
  page select. `00 01 09 0C 00 00` = page 1, R9 = 0x0C (HPL/HPR off, LOL/LOR on), back to page 0.
  VCO = p1 R18 (LOL gain), TCXO = p1 R19 (LOR gain).
- Any I²C device can also be reached with I2C_OPERATION 0x6A, including reads.
- Routing (§2.12): left ADC = mic; right ADC = FM demod; right DAC = VCTCXO; left DAC = speaker in RX and
  **VCO in TX**. Right and left DAC together give **two-point modulation**; adjust the skew with
  MODOUT_CONFIG 0x41 and the level with MOD_GAIN 0x2C.

## 7. Observed but undocumented

- **TYPE 6 = NXDN/DCR** (later firmware than the 2015 doc). Fields seen:
  - `06 47` NXDN_CALL_OPTION, 5 B; `82` NXDN, `42` DCR.
  - `06 77` NXDN_SR (RAN).
  - DIGC_DATA_FRAME sent under TYPE **0** with a **16-bit length**: `43 [prop][len u16][data]`, e.g. `43 C0 00 0A …`.
- **dPMR fields from the old list** (0x40 CCH, 0x44 CCH_UE, 0x48/49 HI, 0x4A END, 0x4D–4F FS2–4, 0x58 ET,
  0x59 HT, 0x5B STAT, 0x5D ARQ, 0x5E WAIT): present in the templates, absent from the 2015 doc.
- **User-flash ops 0x90–0x94**: FLASH_HEAD/DATA/START/CTRL/RW, templates only. Example:
  `23 94 03 F0 00 40` → reads 64 B at 0x03F000.
- `2B` MODEL_SEL, `3F` READ_MEM (`20 3F 53 1E`), `3D` as VOX_ENERGY `[u16]` (the doc says CTC_PARAM, 23 B).
- **Hardware-variant constants** (`examples/scripts/VAR_SET.txt`):

  | Board | READY (CARRIER_READY) | CODEC | OPTION1/2 (CALL_OPTION) | MODEL |
  |-------|-----------------------|-------|-------------------------|-------|
  | 3257 + WM8758 + RDA1847 | 01 | 02 | 71 / 00 | 50 |
  | 3257/3926 + AIC3204 + SCT3700 | 02 | 31 or 01 | C1 or 71 / 80 | 30 |
  | 3926 + AIC3204 + RDA1847 | 01 | 01 | 71 / 00 | 10 |

  CARRIER_READY=2 ("demod inverted") is used with the SCT3700 RF chip and 1 with the RDA1847.
  CODEC_SELECT `0x31` has an undocumented high nibble.

## 8. Recipes (verified against vendor traffic)

**Init (DMR boot loader, L2).** Each step is acknowledged with `<TYPE> <FID> 00`.

| step | packet | purpose |
|------|--------|---------|
| 1 | `00 10 04` | VOCODER_SEL AMBE+2; wait up to 3 s |
| 2 | `03 2E 34` | codec I²C address |
| 3 | `03 2D 02` | codec = WM8758; wait 1 s |
| 4 | (codec bypass writes) | codec register setup |
| 5 | `00 1A 02` | PROCESS_MODE L2 |
| 6 | `05 77 cc` | DMR_CC |
| 7 | `05 79 o0 o1 o2 o3 00` | DMR_CALL_OPTION |
| 8 | `00 1C 00 00` | DEMOD_GAIN auto |
| 9 | `00 1D ff` | REPORT_FIELD |
| 10 | `00 2C hh ll` | MOD_GAIN |

**RX.**

1. Send `00 18 01 00 00` (RX), then `05 6F 01` (slot), then `00 19 00` and `00 19 01|02` (carrier lost, then ready).
2. The chip reports:
   - `30 7F xx` slot found
   - `30 1B 04|05` sync
   - `30 77 cc 43 01 09 <LC>` header
   - `30 77 cc 43 11 09 <LC>` voice superframe, reported once
3. The call ends on `30 77 cc 43 02 09 <LC>` (terminator) or `30 1B 08` (sync lost). Then send `00 19 00`.

**TX.**

1. Send `05 6F 81`, then `00 18 02 00 00`.
2. Send `05 77 cc 43 01 09 <LC>` (header), then `05 77 cc 43 11 09 <LC>`. Each is acknowledged with `20 43`.
3. The vocoder runs from the mic. Pace DATA_FRAMEs about 60 ms apart and send the next one only after
   the chip has accepted the previous one.
4. End with `05 43 02 09 <LC>`. The chip acknowledges `20 43`, then `20 17 0A`. Then send `00 18 00 00 00`.

**Analog (DMR boot loader).**

1. Send `00 1A 80`, `00 18 03 00 00`, `00 26 cfg code` (subaudio), then `05 78` (DMR_CALL_START) to key up.
2. The chip reports `30 26 81 cc` when the tone is found and `30 26 85 cc` when the tail is detected.
3. Stop with `00 21`.

**Queries.**

| packet | answer |
|--------|--------|
| `23 32` (Q_SW_VER) | `23 32 0A "V2.01.01PF"` |
| `23 1E 00` (BER_REPORT) | `23 1E [valid][secs][errs][ppm]` |

## 9. Doc errata (doc vs this firmware)

- DMR examples in doc §2.5 use TYPE `08`, and §2.10 uses `00`. Table 1-3 and all vendor traffic use **`05`**.
- Table 1-5 lengths that are wrong:

  | field | table says | correct | basis |
  |-------|------------|---------|-------|
  | BER_REPORT response | 10 | 12 | sum of its fields; traffic |
  | DMR_CALL_START | 4 | 1 | section text; traffic |
  | DMR_OFFSET | 9 | 5 | section text |
  | DPMR_SEND_AD | 1 | 2 | section text |
  | DIGC_DATA_FRAME rate ¾ | 12 B | 18 B | bit table and ETSI |

- DMR_GROUP_ID: Table 1-5 gives 0x36, but §1.2.40 gives 0x29.
- ANALOG_FEATURE and VOCODER_SEL are both printed as "0x010"; ANALOG_FEATURE is really 0x0A.
- DMR_CALL_OPTION o0 bit 5 (IQ-RX) has the opposite polarity from DPMR_CALL_OPTION's. As printed, the
  two tables disagree.
- The `CommandFormatList.txt` 0x20/0x21/0x22 = PROCESS_MODE/NEW_EVENT/DEMOD_GAIN numbering is obsolete.
  Real: 1A/1B/1C, and 20/21/22 = CALL_START/CALL_STOP/CONNECT.
- Vendor scripts send `REPORT_FIELD` with LEN=1 and no mask byte. Templates `CALL_OPTION 00 47 00`,
  `WRITE_RSSI` (10-byte 0x6C) and `MIC_GAIN` (which uses FID 0x69, the speaker gain) are stale.
  So is the commented-out `03 7A 00` "CARRIER_LOST" in `L2_CallEnd` (a stray FID, not DMR_OFFSET).
  `buildmap.py` lists all of these as PROBLEMS or ⚠; ignore them.
- FID 0x41: the old list's DPMR_TCH (TYPE 3, read as `33 41` in a template) collides with the 2015 doc's
  MODOUT_CONFIG (written under TYPE 5 in traffic). The TYPE presumably disambiguates; unverified.

## 10. Open questions (need the hardware)

- The exact READY / CODEC / OPTION / MODEL constants the stock D878UV firmware sends. Its RF chip is the
  AT1846S (baseband mode, so the "RDA1847" rows of the variant table apply) and its codec is referenced as
  AIC3204. Read the values from the stock `sct_set_*` call sites (`tools/sctfields.py`).
- The stock firmware's unknown fields 0x07, 0x3B and 0x73 (0x40–0x4A and 0x58–0x5E are the old dPMR list;
  0x70 is EQUALIZER_FILTER).
- DMR_CALL_SLOT bit 5 (direct TDMA?) and the reverse-channel modes (DMR_CALL_OPTION o0 = 2).
- Whether DMR easy mode (PROCESS_MODE 3) works on this board (not with SCT3700).
- The meaning of TYPE-0 `0x55` PROTOCOL_OPTION `80` in a dPMR receive init (the doc lists it as TYPE 3).
