# CT3258 (SCT3258TD) Baseband — Host Driver Guide

> **Audience:** firmware engineers, and LLMs generating firmware, writing the MCU-side driver for the SICOMM
> CT3258 DMR/dPMR baseband (AnyTone D868UV/D878UV and similar). This file is self-contained.
>
> **How to read it:** rules marked **MUST** / **MUST NOT** are hard protocol requirements. Every fact
> carries a confidence tag:
> - `[DOC]` — the vendor's *Packet Interface of CT3258* v1.0 (2015).
> - `[TRAFFIC]` — seen in vendor test traffic for this firmware (v2.01.x).
> - `[INFERRED]` — reasoned but unverified.
>
> When `[DOC]` and `[TRAFFIC]` conflict, this guide already states the traffic-correct value.
> **Do not invent values for anything listed under "Unknowns" (§13); make them configurable.**

---

## 1. What the chip is

| Item | Value |
|------|-------|
| Function | DMR (ETSI TS 102 361) + dPMR (TS 102 490/658) baseband: 4FSK modem, L1+L2 (optionally L3), AMBE+2 vocoder, analog FM audio processing (CTCSS/DCS, DTMF, compander) |
| Core | Proprietary 16-bit DSP. The host never runs code on it; it only exchanges packets |
| Host link | **HPI** (doc: 16-bit, low byte first; the D878UV wires it as an 8-bit bus, sending each 16-bit word MSB first, so bytes go out in packet order) or a serial port. Identical packet format on both `[DOC]` |
| Codec (I²C, behind the chip) | TI TLV320AIC3204, Wolfson WM8758B, or ES8338 `[DOC]` |
| RF transceiver | SICOMM SCT3700 (SPI, IQ mode) or RDA1847-class (baseband mode) `[DOC]`. **D878UV: AT1846S, baseband mode** (§13) |
| Control lines | RESET, **INT0** (wake from sleep), **NMI** (soft restart / wake from halt), RF_TIMING output (DMR slot timing) |

### Analog wiring (stereo codec) `[DOC]`

| Codec port | Connected to |
|------------|--------------|
| Left ADC | microphone |
| Right ADC | FM discriminator (demod) |
| Right DAC | VCTCXO modulation input |
| Left DAC | speaker/line out in RX; **VCO modulation in TX** |

Together the two DACs give **two-point modulation**. Tune it with `MODOUT_CONFIG` (0x41, delay) and `MOD_GAIN` (0x2C, level).

---

## 2. Boot sequence

1. Assert, then release, RESET.
2. Over HPI, write the **boot loader: exactly 1024 16-bit words** `[DOC]`. The chip starts executing it
   immediately.
3. The boot loader loads the application from the chip's embedded flash and starts it.
4. Optionally wait for `ACK_MESSAGE` code 1, "reset done, ready" `[DOC]`. Otherwise issue
   `Q_SW_VER` until it answers.

There are **two boot loaders, DMR and dPMR. The one loaded fixes the chip's mode** `[DOC]`:
- In DMR mode, TYPE-3 (dPMR) packets are rejected.
- In dPMR mode, TYPE-5 (DMR) packets are rejected.

A DMR radio **MUST** load the DMR boot loader.

The boot loader images are not covered here; they come from the vendor update package. Flash
programming uses TYPE-4 packets (§12).

---

## 3. Packet format

```
offset: 0    1    2    3       4       5      6 ...                  ...
        84   A9   61   LEN_hi  LEN_lo  TYPE   FIELD_0 ... FIELD_n-1  [2F PAR]  [00]
        └ START_BYTES ┘└─ LEN (u16 BE) ┘       └──── LEN bytes ────────────┘   pad
```

- **START_BYTES** are always `84 A9 61` `[DOC]`.
- **LEN** = total bytes of all fields (+2 if the parity field is present). It excludes the 6-byte header
  and the pad.
- **TYPE**: see §4.
- **FIELD** = `FID (1 byte)` + data. Each FID's data length is fixed or self-describing (§6). One packet
  MAY carry several fields, concatenated in order.
- **Parity** (optional, off at reset): a trailing field `2F PAR`, where PAR = XOR of every byte from
  `LEN_hi` through the `2F`. LEN includes these 2 bytes.
- **Pad**: if the total packet length (header + fields + parity) is **odd**, append one `0x00`. LEN
  does not count it. `[DOC]` `[TRAFFIC]` (HPI is 16-bit.)
- All multi-byte values inside fields are **big-endian (MSB first)** unless noted.
- Over HPI, word *k* carries packet bytes *2k* (low byte) and *2k+1* (high byte).

### 3.1 Encoder (pseudo-C)

```c
size_t ct_encode(uint8_t type, const uint8_t *fields, size_t flen, bool parity, uint8_t *out) {
    size_t n = 0;
    uint16_t len = flen + (parity ? 2 : 0);
    out[n++] = 0x84; out[n++] = 0xA9; out[n++] = 0x61;
    out[n++] = len >> 8; out[n++] = len & 0xFF; out[n++] = type;
    memcpy(&out[n], fields, flen); n += flen;
    if (parity) {
        uint8_t x = 0x2F;
        for (size_t i = 3; i < n; i++) x ^= out[i];   // LEN_hi..last field byte, plus the 0x2F
        out[n++] = 0x2F; out[n++] = x;
    }
    if (n & 1) out[n++] = 0x00;                      // 16-bit pad, not counted in LEN
    return n;
}
```

### 3.2 Receiver / parser

1. Hunt for `84 A9 61`, then read LEN and TYPE.
2. Read LEN bytes. If (6 + LEN) is odd, read and discard one pad byte.
3. If parity is enabled, verify and strip the `2F PAR` trailer. On mismatch, drop the packet (§5.4).
4. Split the payload into fields. The rule depends on the packet's TYPE:

| TYPE | Field layout |
|------|--------------|
| Write echo (`00`, `03`, `05`, `40` with LEN 2) | exactly `[FID][status]` |
| Read response (`2x`, `3x` except `30`) | **one** field, `FID` + rest of payload |
| `20` with LEN 1 | `[FID]` only (`20 43` = data frame accepted) |
| `30` report | **one or more** fields; split using the field-length function (§6.1) |

`ACK_MESSAGE` (`17 cc`) is always 2 bytes, whatever the TYPE.

---

## 4. TYPE byte

```c
#define CT_T_AMBE_BYPASS  0x80  // payload is forwarded to the external AMBE vocoder
#define CT_T_CODEC_BYPASS 0x40  // bytes after TYPE go raw over I2C to the codec (§10)
#define CT_T_READ         0x20  // 0 = write, 1 = read/report
#define CT_T_FAR          0x10  // 0 = near end (ours), 1 = far end (received over the air)
#define CT_T_CLASS_MASK   0x0F
#define CT_T_CTRL         0x00  // control: chip config, call setup
#define CT_T_DPMR         0x03  // dPMR protocol fields (dPMR boot loader only)
#define CT_T_PROG         0x04  // flash programming
#define CT_T_DMR          0x05  // DMR protocol fields (DMR boot loader only)
#define CT_T_NXDN         0x06  // NXDN/DCR [TRAFFIC] - undocumented
```

| TYPE | Meaning |
|------|---------|
| `00` / `03` / `05` / `06` | MCU write (control / dPMR / DMR / NXDN) |
| `20` / `23` / `25` | read near-end (request and response) |
| `33` / `35` | read far-end (what was received from the other radio) |
| `30` | **unsolicited report** from the chip: events and received-call fields |
| `20` | also used by chip ACK frames: `20 43` (data frame accepted), `20 17 xx` (ACK_MESSAGE) |
| `40` | codec bypass. Every write is answered `40 17 00` |

- **FIDs are one global namespace.** TYPE routes the packet but does not change what a FID means
  (except §11). A `30` report can carry DMR FIDs (0x77, 0x7B, 0x7F, 0x43…).
- **MUST** send DMR fields with TYPE `05`. The vendor doc's DMR examples show `08` (and `00` in places);
  that is a doc error. `[TRAFFIC]`

---

## 5. Transaction model

### 5.1 Rules

- **One outstanding request at a time.** Every MCU packet gets exactly one response. Responses are
  never ACKed. `[DOC]`
- A write response echoes the **last** field of the request: `<TYPE> <FID_last> 00`.
  Example: request `00 | 20 12 | 19 01` → response `00 19 00`.
- **Match responses by FID, not by TYPE.** Read responses may come back with a different TYPE than the
  request: `20 6C` → `23 6C …`. `[DOC]`
- Unsolicited `30` reports and `20 17 0A` completions can arrive **at any time**, including between a
  request and its response. **MUST** route them to an event queue rather than treating them as the
  pending response.
- Timeout: a response is due within **40 ms** `[DOC]`. Then resend (idempotent writes) or fail.
  Slow commands:

| Command | Allow |
|---------|-------|
| VOCODER_SEL (0x10), which loads the vocoder from flash | **3 s** |
| CODEC_SELECT (0x2D) | **1 s** |
| CHAN_D (0x01), DIGC_DATA_FRAME (0x43) | 80 ms (the first frame also waits out header + preamble + silence) |
| `17 0A` after the last frame of a transmission | about 400 ms; **MUST** wait for it before the next step |

### 5.2 Response status

The status byte in a write echo is `00` = OK. Failures come back as `ACK_MESSAGE` (FID 0x17) instead of
the echo. The chip still answers with the echo when it could identify the field despite an error. `[DOC]`

| code | meaning | code | meaning |
|------|---------|------|---------|
| 0 | no error | 8 | SLD request timeout |
| 1 | reset done, ready for commands | 9 | TCH request timeout |
| 2 | field length exceeds max | **10** | **far-end message completely sent — NOT an error** |
| 3 | parity error | 11 | error in called/own ID |
| 4 | unknown command | 12 | chip not activated |
| 5 | LEN ≠ field length | 13 | unsupported feature |
| 6 | field processing error | 14 | function not loaded |
| 7 | I²C write error | 15 | odd-byte error |

### 5.3 Driver skeleton

```c
on_packet(type, fields[]):
    if type == 0x30:                       -> for each field: post_event(fid, data)
    elif fields[0].fid == 0x17:
        if code == 10:                     -> post_event(TX_COMPLETE)
        elif pending:                      -> complete(pending, ERR(code))
        else:                              -> post_event(CHIP_STATUS, code)   // e.g. 1 = ready after reset
    elif pending and fields[0].fid == pending.expect_fid:
                                           -> complete(pending, fields[0])
    else:                                  -> log_unexpected()
```

### 5.4 Parity

- Enable parity with `PARITY_ENABLE` (0x16 = 01). It **MUST** be the only field in its packet.
- After that, every packet in both directions carries `2F PAR`.
- If a chip-initiated packet fails parity, drop it silently. Re-query if you need the data. `[DOC]`

---

## 6. Field reference

Len = total field bytes **including** the FID (`var` = see §6.1).

| Access code | Meaning |
|-------------|---------|
| W | write-only |
| R | query (request is the FID alone) |
| RW | readable |
| RWF | readable near and far end |
| IND | reported by the chip only |

Gains written "Q.11" are u16 with 2048 = 0 dB. Bit fields are listed MSB first. Src: DOC = vendor
document; TRAFFIC = known only from vendor traffic/templates (use with care).

<!-- GENERATED:driver-fields -->
| FID | Name | TYPE | Len | Access | Src | Data layout (after FID) |
|-----|------|------|-----|--------|-----|-------------------------|
| 0x01 | CHAN_D | 0 | var | W | DOC | [n][n bytes AMBE+2 bits; 36 B / 80 ms] (dPMR only) |
| 0x02 | VOCODER_CMODE | 0 | 2 | W | DOC | bits {AMBE_COMP,0,0,0,NS,0,TD,AGC}; dflt 0x08 |
| 0x05 | AFC_CONFIG | 0 | 3 | RW | DOC | W:[s8 mixer offset Hz][rsvd]  R-req:[tc]  R-resp:[s8 offset Hz][rsvd]  (SCT3700 only) |
| 0x06 | COMPANDER_CONFIG | 0 | 8 | W | DOC | [interval u8 (24k samples)][tx_ref u16][rx_ref u16][alpha u16] |
| 0x08 | VOCODE_TONE | 0 | var | RW | DOC | [cfg: b2 freq-present, b1 far, b0 on][tone 0x05-0x7A=n*31.25Hz, 0x80-0xA3 DTMF/KNOX/call-progress][amp s8 dB]([freq u16]) |
| 0x0A | ANALOG_FEATURE | 0 | 3 | W | DOC | u16: b0 DTMF det, b1 DTMF after de-emph, b2 MSK, b3 compander (analog vocoder only) |
| 0x10 | VOCODER_SEL | 0 | 2 | W | DOC | 4=AMBE+2, 16=analog. Loads from flash: 1-3 s response |
| 0x12 | VOCODER_INI | 0 | 2 | W | DOC | [0] |
| 0x14 | CHIP_RESET | 0 | 1 | W | DOC | soft restart (=NMI), firmware not reloaded |
| 0x15 | CHIP_LOWPWR | 0 | 2 | W | DOC | b5 pd ext vocoder, b4 pd codec, b3:0 mode 0 normal/3 periph off/4 idle/5 sleep(wake INT0)/6 halt(wake NMI) |
| 0x16 | PARITY_ENABLE | 0 | 2 | W | DOC | 0/1; must be the only field in its packet |
| 0x17 | ACK_MESSAGE | 0 | 2 | IND | DOC | [code] see ACK codes; 0x0A = far-end send complete (not an error) |
| 0x18 | WORK_MODE | 0 | 4 | RW | DOC | [mode: b7 2pt-mod off, b6 3700 cal loop, b3:0 0 idle/1 rx/2 tx/3 duplex][modem loop<<4 ¦ audio loop][debug] |
| 0x19 | CARRIER_READY | 0 | 2 | W | DOC | b2 mute on ID/CTCSS mismatch; b1:0 0 lost / 1 ready / 2 ready+inverted demod |
| 0x1A | PROCESS_MODE | 0 | 2 | W | DOC | 2 L2, 3 easy (L3), 0x80 analog, 0x83 auto analog/dPMR; 0x82 seen in traffic |
| 0x1B | NEW_EVENT | 0 | 2 | IND | DOC | [event] 4 data sync, 5 voice sync, 8 sync lost, 12/13 carrier det/lost, 14 unsupported, 15 wrong vocoder |
| 0x1C | DEMOD_GAIN | 0 | 3 | RW | DOC | u16 Q.11 (2048 = 0 dB); 0 = auto |
| 0x1D | REPORT_FIELD | 0 | 2 | W | DOC | mask; DMR: b7 NEW_EVENT, b6 DMR_FLC, b5 CSBK, b0 SLOT_TYPE/EMB; dflt 0x70 |
| 0x1E | BER_REPORT | 0 | 2 | RW | DOC | req:[dur s, 0=all]  resp:[valid][secs u16][errors u32][ppm u32] (12 B incl FID) |
| 0x1F | ANALOG_TONE | 0 | 18 | W | DOC | [ctrl: b7 to MOD port, b6:0 repeats 0 stop/127 inf][f11 f12 f21 f22 u16 Hz][a11..a22 u8 Q.6][len1 len2 u16 ms] |
| 0x20 | CALL_START | 0 | 2 | W | DOC | [M2:0 V1:0 F1:0 EP] (dPMR easy mode); analog uses 0x12 in traffic |
| 0x21 | CALL_STOP | 0 | 1 | W | DOC | ends dPMR/analog/DMR-easy call; chip sends 17 0A when done |
| 0x22 | CONNECT | 0 | 2 | W | DOC | [MVFE] dPMR, HT=1 |
| 0x23 | DISCONNECT | 0 | 2 | W | DOC | [MVFE] dPMR, HT=2 |
| 0x24 | DPMR_ACK | 0 | 2 | W | DOC | [MVFE] dPMR, HT=3 |
| 0x25 | SYSTEM_INFO | 0 | 2 | W | DOC | [MVFE] dPMR, HT unchanged |
| 0x26 | ANALOG_SUBAUDIO | 0 | var | RW | DOC | [cfg: b7 DCS, b6 ext set, b5 neg pol, b4 blind, b3 auto-pol, b2:1 tail, b0 FOUND][code 1-108 ¦ 255 arbitrary]([u16 0.1Hz or DCS hex][a1 u16][a2 u16]) |
| 0x27 | CALL_MATCH | 0 | 2 | IND | DOC | b7:4 group#, b3 CC mismatch, b2 reason, b1 group call, b0 called-ID mismatch |
| 0x28 | ADDRESSING_MODE | 3 | 2 | W | DOC | b3:1 dial-mask len, b0 configured (BCD) addressing (dPMR) |
| 0x29 | GROUP_ID | 3 | 5 | RW | DOC | dPMR: 7 BCD + group# nibble (4 B). DMR_GROUP_ID shares 0x29 per section 1.2.40 (5 B data) |
| 0x2A | SCRAMBLER_SEED | 0 | var | RW | TRAFFIC | [type 0 off / 1 32-bit (dPMR) / 4 16-bit][seed 0/4/2 B]; types 2,3 (8/24 B) only in templates |
| 0x2B | MODEL_SEL | ? | 2 | W | TRAFFIC | undocumented; MODEL_VAR 0x10/0x30/0x50 by HW variant |
| 0x2C | MOD_GAIN | 0 | 3 | RW | DOC | u16 Q.11 (2048 = 0 dB) |
| 0x2D | CODEC_SELECT | 0 | 2 | W | DOC | 1 TLV320AIC3204, 2 WM8758B, 3 ES8338; 0x31 seen for SCT3700 variants. ~1 s response |
| 0x2E | SET_I2C_ADDRESS | 0 | 2 | W | DOC | 8-bit codec write address, dflt 0x34 (WM8758) |
| 0x2F | SYNC_MISS_COUNT | 0 | 2 | W | DOC | 0-254 misses before NEW_EVENT 8; 255 never (dflt) |
| 0x30 | Q_PRO_STR | 0 | 1 | R | DOC | resp:[n][ascii] e.g. 'CT3258F' |
| 0x31 | Q_HW_VER | 0 | 1 | R | DOC | resp:[n][ascii] |
| 0x32 | Q_SW_VER | 0 | 1 | R | DOC | resp:[n][ascii] e.g. 'V2.01.01PF' |
| 0x33 | Q_CID_SN | 0 | 1 | R | DOC | resp:[customer 3 B BCD][serial 5 B BCD] |
| 0x36 | DMR_GROUP_ID | 5 | 6 | RW | DOC | 8 BCD + group# (table says 0x36, section says 0x29 - unverified) |
| 0x39 | DC_OFFSET | 0 | 13 | RW | DOC | [adcL adcR dacL dacR s16][dac gainL gainR u16 Q.11]; R(3700): req [tc] resp [dcL dcR ampL ampR u16][IQ energy u32][ratio u8] |
| 0x3C | ANALOG_CONFIG | 0 | 12 | W | DOC | [mode bits][tx pre-limiter Q.11][tx post Q.12][CTCSS Q.12][DCS Q.12][rx vol Q.11] |
| 0x3D | CTC_PARAM | 0 | 23 | W | DOC | CTCSS thresholds + 55 Hz tail cfg (doc). Templates use 0x3D as VOX_ENERGY [u16] - conflict |
| 0x3E | VOCODER_IO_SET | 0 | 2 | W | DOC | b6 mod-in MCU, b5:4 enc-out, b3 dec-in MCU, b2 demod-out MCU (dPMR record/playback) |
| 0x3F | READ_MEM | ? | var | R | TRAFFIC | undocumented; template 20 3F 53 1E |
| 0x40 | DPMR_CCH | 3 | 11 | RWF | TRAFFIC | old doc: [frame# 0-3][9 B CCH] |
| 0x41 | MODOUT_CONFIG | 0 | 6 | W | DOC | [s8 LOR-vs-LOL delay, 10.4 us steps, +-40][4 rsvd] |
| 0x42 | IQCOMP_COEF | 0 | 10 | RW | DOC | [mode b6 rx-cal b2 tx-cal][rx amp][rx phi][tx amp][tx phi] u16 Q.14 (SCT3700) |
| 0x43 | DIGC_DATA_FRAME | 0,3,5 | var | RWF | DOC | [prop][n][n bytes]. DMR prop: b4 voice burst, b3:0 data type; dPMR prop: b7 valid, b6 last, b5 FEC err, b3:0 type |
| 0x44 | DPMR_CCH_UE | 3 | 8 | RWF | TRAFFIC | old doc: [frame#][6 B] |
| 0x46 | DPMR_PREAMBLE_LENGTH | 0,3 | 3 | W | DOC | [extra preamble x20 ms][silence x20 ms] |
| 0x47 | DPMR_CALL_OPTION | 3 | 6 | W | DOC | [b7 slot timing, b6 SQ, b5 IQ-rx, b4 RF ctl, b3:0 PS headers][b7 IQ-tx, b6 wrong-vocoder rpt, b5:0 voice delay x40ms][b7 rpt 1B09/1B0A][2 rsvd]. Also NXDN option under TYPE 6 |
| 0x48 | DPMR_HI | 3 | 16 | RWF | TRAFFIC | old doc: 120-bit header info |
| 0x49 | DPMR_HI_UE | 3 | 10 | RWF | TRAFFIC | old doc: 72-bit un-encoded HI |
| 0x4A | DPMR_END | 3 | 6 | RWF | TRAFFIC | old doc: 72-bit END |
| 0x4B | DPMR_END_UE | 3 | 4 | RWF | DOC | [ET2 ARQ2 WAIT4][STATUS5 000][0] |
| 0x4C | DIGC_FS1 | 3 | 7 | RWF | DOC | 6 B pattern; with WORK_MODE debug 2 = 4FSK test pattern (DMR too) |
| 0x4D | DPMR_FS2 | 3 | 4 | RWF | TRAFFIC | old doc |
| 0x4E | DPMR_FS3 | 3 | 4 | RWF | TRAFFIC | old doc |
| 0x4F | DPMR_FS4 | 3 | 7 | RWF | TRAFFIC | old doc |
| 0x50 | DIGC_CALLED_ID_BIN | 3,5 | 4 | RWF | DOC | u24 |
| 0x51 | DIGC_OWN_ID_BIN | 3,5 | 4 | RWF | DOC | u24 |
| 0x52 | DPMR_CALLED_ID_BCD | 3 | 5 | RWF | DOC | 7 BCD digits + pad nibble; 0xF = undialled |
| 0x53 | DPMR_OWN_ID_BCD | 3 | 5 | RWF | DOC | 7 BCD digits + pad nibble |
| 0x54 | DPMR_M_V_F_E | 3 | 2 | RWF | DOC | [M2:0 V1:0 F1:0 EP] |
| 0x55 | DPMR_PROTOCOL_OPTION | 3 | 2 | W | DOC | b7 TS102658, b6 NDR, b5 mode3, b4 maint rpt, b1 new all-call map, b0 12.5 kHz |
| 0x56 | DPMR_SLD | 3 | 4 | RWF | DOC | 18-bit slow data, left-aligned |
| 0x57 | DPMR_HT_CI_PM | 3 | 3 | RWF | DOC | [HT4 CI10:7][CI6:0 PM] |
| 0x58 | DPMR_ET | 3 | 2 | RWF | TRAFFIC | templates only |
| 0x59 | DPMR_HT | 3 | 2 | RWF | TRAFFIC | templates only |
| 0x5A | DPMR_CI | 3 | 3 | IND | DOC | [CI10:3][CI2:0 00000] |
| 0x5B | DPMR_STAT | 3 | 2 | RWF | TRAFFIC | old doc: 5-bit status |
| 0x5C | DPMR_CC | 3 | 4 | RWF | DOC | 24-bit dibit colour code |
| 0x5D | DPMR_ARQ | 3 | 2 | RWF | TRAFFIC | templates only |
| 0x5E | DPMR_WAIT | 3 | 2 | RWF | TRAFFIC | templates only |
| 0x5F | DPMR_SEND_SF | 3 | 1 | W | DOC | send superframe |
| 0x60 | DPMR_SEND_HEADER | 3 | 1 | W | DOC | send header frame |
| 0x61 | DPMR_SEND_END | 3 | 1 | W | DOC | send end frame |
| 0x62 | DPMR_SEND_AD | 3 | 2 | W | DOC | [MVFE] appended data (TS 102 658). Table says len 1, section shows 2 |
| 0x68 | DIGI_MIC_GAIN | 0 | 3 | W | DOC | u16 Q.11, digital mode only |
| 0x69 | DIGI_SPEAKER_GAIN | 0 | 3 | W | DOC | u16 Q.11, digital mode only |
| 0x6A | I2C_OPERATION | 0 | var | RW | DOC | W:[dev][reg][n][n bytes]  R-req:[dev][reg][n]  R-resp:[n bytes] |
| 0x6B | MISC_GAIN | 0 | 13 | W | DOC | [IQ tx][IQ rx][CTCSS/DCS rx][cal freq] u16 Q.11 [DC cfg b1 en b0 manual][3 rsvd] |
| 0x6C | SQ_LEVEL | 0 | 13 | RW | DOC | W:[gain adj s8][ext LNA][forced RF gain][OOBE intv][OOBE hiD loD hiA loA u16]  R-resp:[NB+137][WB+137][OOBE u16][inband u16] |
| 0x6D | SPI_OPERATION | 0 | 3 | W | DOC | [reg][val] to SCT3700 |
| 0x6E | DMR_SLC | 5 | 5 | IND | DOC | 28-bit short LC (from BS) |
| 0x6F | DMR_CALL_SLOT | 5 | 2 | W | DOC | b7 tx call, b6 update TX timing from RX, b5? direct TDMA, b3:0 0 any/1/2/3 both(rx) |
| 0x70 | EQUALIZER_FILTER | 0 | 12 | W | DOC | [b5 TX, b4 en, b3:0 filter 1-3][a1 a2 b0 b1 b2 Q.14] biquad @24 kHz |
| 0x76 | DMR_FLC | 5 | 4 | RW | DOC | [PF REV FLCO6][FID][service options] |
| 0x77 | DMR_CC | 5 | 2 | RW | DOC | colour code 0-15. Under TYPE 6 = NXDN RAN/SR |
| 0x78 | DMR_CALL_START | 5 | 1 | W | DOC | easy mode / analog TX start (table says len 4; section+traffic say 1) |
| 0x79 | DMR_CALL_OPTION | 5 | 6 | W | DOC | [b7 random fill, b6 SQ, b5 IQ-rx, b4 RF ctl, b3 3700 slot TX, b2 RF_TIMING in rx, b1:0 0 BS/1 direct/2 direct+rev][b7 IQ-tx, b5:0 voice delay][b7:4 CACH verify, b3:0 LC hdr repeats][report-repeat mask][rsvd] |
| 0x7A | DMR_OFFSET | 5 | 5 | W | DOC | [s16 offset x41.7us][u16 pulse length x41.7us] (table says 9) |
| 0x7B | DMR_SLOT_TYPE | 5 | 2 | IND | DOC | [CC4][data type4] |
| 0x7C | DMR_EMB | 5 | 2 | IND | DOC | [CC4][PI][LCSS2][rsvd] |
| 0x7D | DMR_CALLED_ID_BCD | 5 | 5 | RWF | DOC | 8 BCD digits, K1 in 0..1, max 16777016; 0xA = wildcard |
| 0x7E | DMR_OWN_ID_BCD | 5 | 5 | RWF | DOC | 8 BCD digits |
| 0x7F | DMR_SLOT_FOUND | 5 | 2 | IND | DOC | b7 BS sync, b6 verified, b5 inverted, b3 AT busy, b2 TC, b1:0 LCSS ¦ MS sync type |
| 0x90 | FLASH_HEAD | 0 | 7 | RW | TRAFFIC | user-flash ops, templates only |
| 0x91 | FLASH_DATA | 0 | var | W | TRAFFIC | templates only |
| 0x92 | FLASH_START | 3 | 3 | RW | TRAFFIC | templates only |
| 0x93 | FLASH_CTRL | 3 | 2 | W | TRAFFIC | 01 init / 00 end; templates only |
| 0x94 | FLASH_RW | 3 | var | RW | TRAFFIC | [addr hi][addr lo? 3 B][n] (+n data on write); templates only |
<!-- /GENERATED:driver-fields -->

### 6.1 Variable-length fields (total length incl. FID)

```c
int ct_field_len(uint8_t fid, const uint8_t *d, bool is_report, uint8_t type) {
    switch (fid) {
    case 0x43: return (type & 0x0F) == 0x00 && !is_report
                      ? 4 + ((d[1] << 8) | d[2])       // NXDN/DCR data frame: 16-bit len [TRAFFIC]
                      : 3 + d[1];                        // [prop][len][data]
    case 0x01: return 2 + d[0];                         // CHAN_D
    case 0x08: return (d[0] & 0x04) ? 6 : 4;            // VOCODE_TONE with optional freq
    case 0x26: return (is_report || d[1] != 255) ? 3 : ((d[0] & 0x80) ? 5 : 9); // SUBAUDIO
    case 0x2A: switch (d[0]) { case 0: return 2; case 1: return 6; case 4: return 4;
                               case 2: return 10; case 3: return 26; } return -1;
    case 0x6A: return 4 + d[2];                         // I2C_OPERATION write
    case 0x30: case 0x31: case 0x32: return 2 + d[0];   // query responses: [n][ascii]
    default:   return fixed_len_table[fid];             // from the table above; -1 if unknown
    }
}
```

Read-response lengths that differ from the write length:

| Field | Response length |
|-------|-----------------|
| BER_REPORT (0x1E) | 12 |
| SQ_LEVEL (0x6C) | 7 |
| Q_CID_SN (0x33) | 9 |
| DC_OFFSET read (0x39) | 15 |

---

## 7. Key fields in detail

### WORK_MODE 0x18 — `[mode][loop][debug]` `[DOC]`

**mode**:
- bits 3:0 = `0` idle, `1` RX, `2` TX, `3` full duplex
- bit 7 = disable two-point modulation
- bit 6 = SCT3700 calibration loop

**loop**: high nibble = modem loop, low nibble = audio loop.

| value | modem loop | audio loop |
|-------|------------|------------|
| 0 | none | none |
| 1 | codec | codec |
| 2 | 4FSK | decimator |
| 3 | packet | vocoder |
| 4 | FEC | FEC |
| 5 | vocoder | packet |
| 6 | decimator | 4FSK |

**debug**:

| value | effect |
|-------|--------|
| 0 | normal |
| 1 | 1 kHz sine on MOD |
| 2 | FS1 4FSK pattern (pattern set by 0x4C) |
| 5 | BER test |
| 9 | 1031 Hz tone instead of mic |
| 10 | TX silence |
| 11 | DMR BER, std 511 pattern |
| 14 | 511 pattern with 1 % BER |

### PROCESS_MODE 0x1A `[DOC]`

| value | mode |
|-------|------|
| `02` | **Layer 2**: chip does L1+L2; MCU does L3 via DIGC_DATA_FRAME. The only digital mode when an SCT3700 is used |
| `03` | Easy mode (L3): chip does call control and ID matching |
| `80` | analog FM |
| `83` | auto-detect analog/dPMR |
| `82` | appears in traffic for mixed DMR receive `[TRAFFIC]` |

### CARRIER_READY 0x19 `[DOC]`

- bits 1:0 = `0` carrier lost, `1` carrier ready, `2` carrier ready with inverted demod polarity
- bit 2 = mute audio if called ID / CTCSS/DCS doesn't match

Boards with an SCT3700 use `02`; boards with an RDA1847 use `01` `[TRAFFIC]`. After CARRIER_READY the
chip starts hunting for sync. If chip-side squelch is enabled (DMR_CALL_OPTION bit 6), it does carrier
detection itself.

### NEW_EVENT 0x1B (report) `[DOC]`

| code | DMR meaning |
|------|-------------|
| `01` | data sync, FEC error |
| `04` | data sync |
| `05` | voice sync (the doc's worked example labels `04` as voice sync; treat both as "synced") |
| `08` | **sync lost → treat as call lost** (threshold: SYNC_MISS_COUNT 0x2F) |
| `0C` / `0D` | carrier detected / lost (chip-side squelch) |
| `0E` | unsupported call |
| `0F` | wrong vocoder |

dPMR uses codes 1–10 differently; see the field table.

### REPORT_FIELD 0x1D — mask of what to report on RX

DMR bits:

| bit | report |
|-----|--------|
| 7 | NEW_EVENT |
| 6 | DMR_FLC |
| 5 | CSBK |
| 0 | SLOT_TYPE / EMB |

Default `0x70`. Vendor DMR scripts send `FF`.

### DIGC_DATA_FRAME 0x43 (DMR) — `[prop][len][pdu]`

`prop`:
- bit 4 = 1 voice burst, 0 data burst
- bits 3:0 = DMR data type

| type | name | pdu bytes | pdu content |
|------|------|-----------|-------------|
| 0 | PI header | 9 | Full LC |
| 1 | Voice LC header | 9 | **Full LC** |
| 2 | Terminator with LC | 9 | **Full LC** |
| — | any voice burst (prop b4 = 1) | 9 | **Full LC** |
| 3 | CSBK | 10 | `[LB PF CSBKO6][FID][8 B data]` |
| 4 | MBC header | 10 | CSBK layout |
| 5 | MBC continuation / last | 12 | — |
| 6 | Data header | 10 | `[G A HC POC][Fmt4 SAP4]…[DstLLID u24][SrcLLID u24][FMF BF7][S Ns3 FSN4]` |
| 7 | Rate ½ data | 12 | — |
| 8 | Rate ¾ data | 18 | (doc says 12; its own bit table sums to 18, which matches ETSI) |
| 9 | Idle | 12 | — |
| 10 | Rate 1 data | 24 | — |

- **Full LC** (9 B) = `[PF R FLCO6][FID][SvcOpts][Dst u24][Src u24]`.
  - FLCO 0 = group voice, 3 = unit-to-unit.
  - SvcOpts bits: 7 emergency, 6 privacy, 3 broadcast, 2 OVCM, 1:0 priority.
- The chip computes **all CRCs and FEC**. CRC positions inside PDUs **MUST** be sent as 0.
- RX reports use the same layout under TYPE `30`, usually preceded by `77 cc` (DMR_CC) in the same packet.

### DMR_CALL_OPTION 0x79 — 5 data bytes `[DOC]`

| byte | bits | meaning |
|------|------|---------|
| o0 | 7 | unused-slot fill: 1 = random, 0 = zeros |
| o0 | 6 | chip-side squelch |
| o0 | 5 | IQ receive (SCT3700) |
| o0 | 4 | chip controls the RF IC |
| o0 | 3 | SCT3700 TX slot gating |
| o0 | 2 | RF_TIMING in RX too |
| o0 | 1:0 | traffic mode: 0 BS/continuous, 1 direct (no reverse channel), 2 direct + reverse channel |
| o1 | 7 | IQ transmit |
| o1 | 5:0 | voice delay × 40 ms |
| o2 | 7:4 | good CACHs before "slot verified" |
| o2 | 3:0 | number of repeated LC headers |
| o3 | 4:0 | report-every-repeat mask: b4 SLC, b3 idle, b2 CSBK, b1 LC header, b0 terminator |
| o4 | — | reserved, 0 |

Values in traffic `[TRAFFIC]`:

| o0..o4 | use |
|--------|-----|
| `81 00 00 00 00` | direct mode, random fill (vendor DMR L2 voice and BER scripts) |
| `C1 00 00 00 00` | same plus chip-side squelch |
| `41 00 10 00 00` | doc example: squelch, CACH verify = 1 |
| `71 00` / `C1 80` | board-variant values from the vendor's per-board config script, `VAR_SET.txt` (§13) |

### DMR_CALL_SLOT 0x6F — 1 byte `[DOC]`

| bit(s) | meaning |
|--------|---------|
| 7 | 1 = TX call, 0 = RX |
| 6 | 1 = derive TX timing from RX timing |
| 3:0 | 0 = any (MS-to-MS direct, no repeater), 1 = slot 1, 2 = slot 2, 3 = both (RX only) |

Examples: `81` = transmit on TS1, `01` = receive TS1, `00` = direct-mode receive. The doc also places a
"Direct TDMA" flag and a reserved bit at bit 3/4, which overlaps the slot nibble — unresolved, so leave
bits 5:4 at 0.

### DMR_SLOT_FOUND 0x7F (report) `[DOC]`

| bit(s) | meaning |
|--------|---------|
| 7 | BS sync (1) / MS sync (0) |
| 6 | slot verified |
| 5 | slot numbering inverted |
| 3 | AT: inbound busy |
| 2 | TC: next outbound channel |
| 1:0 | BS sync: LCSS. MS sync: 0 none, 1 TDMA-direct sync 1, 2 TDMA-direct sync 2 |

Example: `87` = BS sync, unverified; `A9` = BS sync, verified.

**Rule:** the chip reports each CACH until `o2[7:4]` good ones have arrived, then reports once with
"verified" set. If the slot number in that verified report differs from the previous report, **re-label
all earlier reports 1↔2**. Before transmitting via a repeater, wait for "verified" and check that AT = 0
(idle).

### DMR_SLOT_TYPE 0x7B / DMR_EMB 0x7C (reports)

- 0x7B: `[CC4][datatype4]`
- 0x7C: `[CC4][PI][LCSS2][rsvd]`

### DMR_FLC 0x76 — `[PF R FLCO6][FID][SvcOpts]` (easy mode)

### IDs — 24-bit binary or 8-digit BCD

| FID | Field | Encoding |
|-----|-------|----------|
| 0x50 | called ID | u24 binary |
| 0x51 | own ID | u24 binary |
| 0x7D | called ID | BCD |
| 0x7E | own ID | BCD |

- BCD rules: K1 ∈ {0,1}, max 16777016, nibble `A` = wildcard. `0A AA AA AA` = all-talkgroups.
- The doc's easy-mode example sends own and called IDs with the two binary FIDs labelled the other way
  round. `[DOC]` defines 0x50 = called, 0x51 = own; follow that.

### CALL_MATCH 0x27 (easy-mode report)

| bit(s) | meaning |
|--------|---------|
| 7:4 | matched group number |
| 3 | CC mismatch |
| 2 | reason (0 no valid called ID, 1 not matched) |
| 1 | group call |
| 0 | called-ID mismatch |

`00` = individual call, matched, CC ok. CC is not FEC-protected, so a valid call can report a CC
mismatch: re-poll before rejecting.

### SQ_LEVEL 0x6C (RSSI)

- **Read:** `20 6C` → response `23 6C [NB][WB][OOBE u16][inband u16]`. dBm = byte − 137.
- **Write (13 B):**

  | bytes | content |
  |-------|---------|
  | 1 | gain adjust (s8 dB) |
  | 1 | external LNA |
  | 1 | forced RF gain |
  | 1 | OOBE interval |
  | 8 | OOBE hi/lo thresholds for digital and analog, u16 each |

- RX calibration (§2.6 of the vendor doc): feed −60 dBm, read WB, then set gain-adjust = −60 − measured.

### ANALOG_SUBAUDIO 0x26 — `[cfg][code]` (+ arbitrary tone data)

`cfg` bits:

| bit(s) | meaning |
|--------|---------|
| 7 | DCS (0 = CTCSS) |
| 6 | extended code set |
| 5 | negative DCS polarity |
| 4 | blind detect |
| 3 | auto polarity |
| 2:1 | tail (CTCSS 120/180/240°, or DCS tail) |
| 0 | FOUND (in reports) |

- `code`: 1-based index into the CTCSS / DCS standard or extended tables (vendor doc §1.2.27).
  `255` = arbitrary, which adds either a u16 frequency in 0.1 Hz (CTCSS) or the DCS code in hex, plus
  filter coefficients a1/a2. The MCU computes them:
  `a1 = round(2048·sqrt(1.999·(1−cos(2·w0))))`, `a2 = round(−2047·512·cos(w0)) + 2^20`, `w0 = f0/1909.9`.
- Reports: `30 26 81 cc` = tone found; `30 26 85 cc` = tail detected (end of transmission).

### SCRAMBLER_SEED 0x2A

Voice scrambler; type 4 = 16-bit seed. **MUST NOT** be enabled on amateur frequencies (obscured
transmissions are prohibited). Not interoperable with other vendors' encryption.

---

## 8. DMR Layer-2 operation (the mode an open firmware should use)

### 8.1 Init

Each step **MUST** get its `TYPE FID 00` echo before the next one.

| # | Packet (TYPE + fields) | Purpose |
|---|------------------------|---------|
| 1 | `00 \| 10 04` | VOCODER_SEL = AMBE+2 (allow 3 s) |
| 2 | `03 \| 2E <i2c>` | codec I²C address (`34` for WM8758) `[TRAFFIC uses TYPE 03]` |
| 3 | `03 \| 2D <codec>` | CODEC_SELECT (allow 1 s) |
| 4 | `40 \| …` | codec register setup (§10) |
| 5 | `00 \| 1A 02` | PROCESS_MODE = L2 |
| 6 | `05 \| 77 <cc>` | DMR_CC (channel colour code 0–15) |
| 7 | `05 \| 79 <o0> <o1> <o2> <o3> 00` | DMR_CALL_OPTION |
| 8 | `00 \| 1C 00 00` | DEMOD_GAIN = auto |
| 9 | `00 \| 1D FF` | REPORT_FIELD |
| 10 | `00 \| 2C <hi> <lo>` | MOD_GAIN (calibrated per radio) |
| 11 | `00 \| 2F <n>` | SYNC_MISS_COUNT (255 = never report) |

### 8.2 RX state machine

```
IDLE --(enter RX)--> send 00|18 01 00 00 (WORK_MODE RX), 05|6F <slot> (CALL_SLOT),
                     00|19 00 then 00|19 <READY>             -> HUNTING
HUNTING  on 30 7F xx (SLOT_FOUND) ............................ track slot / verified / AT
         on 30 1B 04|05 (data/voice sync) .................... -> SYNCED
SYNCED   on 30 [77 cc] 43 01 09 <LC> ......................... voice header: parse src/dst/FLCO
         on 30 [77 cc] 43 11 09 <LC> ......................... voice superframe (reported ONCE per call)
         on 30 [77 cc] 43 03 0A <CSBK> / 06 0A <hdr> / ... ... data / control
         on 30 [77 cc] 43 02 09 <LC> ......................... terminator -> CALL_END
         on 30 1B 08 ......................................... sync lost -> CALL_END
CALL_END send 00|19 00 (carrier lost); re-arm with 00|19 <READY> -> HUNTING
```

Audio flows codec → vocoder inside the chip. **The MCU does not handle voice bits in DMR L2.**

### 8.3 TX state machine

```
1. 05|6F 81             DMR_CALL_SLOT: TX on slot 1 (00/80 for direct mode)
2. 00|18 02 00 00       WORK_MODE TX (or 03 for duplex)
3. 05|77 cc 43 01 09 <LC>   voice LC header      -> expect 20 43
4. 05|77 cc 43 11 09 <LC>   start voice superframes -> expect 20 43   (mic audio now on air)
   ... PTT held: nothing to send; the chip repeats superframes with the same LC ...
5. 05|43 02 09 <LC>     terminator               -> expect 20 43, then 20 17 0A (~400 ms)
6. 00|18 00 00 00       WORK_MODE idle (or back to RX)
```

- Pace consecutive DIGC_DATA_FRAMEs about **60 ms** apart (one TDMA frame). Never queue a second one
  before the first is acknowledged with `20 43`. `[DOC]`
- **Repeater access:** first sync to the BS (RX state machine until SLOT_FOUND has "verified" set).
  If the repeater is idle, send a CSBK (`43 03 0A …`, BS activation) and wait for downlink sync. Then
  transmit on the assigned slot only when AT = 0.

### 8.4 Analog FM (same DMR boot loader)

- **RX:** `00|1A 80` → `00|18 01 00 00` → `00|26 <cfg> <code>` → `00|19 <READY>`.
  Watch for `30 26 81 cc` (tone found) and `30 26 85 cc` (tail).
- **TX:** `00|1A 80` → `00|18 02 00 00` (or 03) → `00|26 …` → `05|78` (DMR_CALL_START keys analog TX)
  → … → `00|21` (CALL_STOP).
- Tune the channel filters, de-emphasis and gains with ANALOG_CONFIG 0x3C:
  - 12.5 kHz FCC: mode bits IF_CH_SEL = 0, BB_CH_SEL = 1.
  - 25 kHz: both 1.

### 8.5 Test / bring-up

| Purpose | Packets / reply |
|---------|-----------------|
| Version check | `23 32` → `23 32 0A "V2.01.01PF"` |
| Audio codec loopback | `00 18 03 11 00` (speak into mic, hear speaker) |
| Audio vocoder loopback | `00 18 03 03 00` |
| DMR BER transmit | `00 18 02 00 0B` + LC frames |
| DMR BER receive | `00 18 01 00 0B`, then poll `23 1E 00` → `[valid][secs u16][errors u32][ppm u32]` |
| Modulation calibration pattern | `00 18 02 00 02` + `03 4C <6-byte pattern>` |

---

## 9. Easy mode (PROCESS_MODE 3) — optional

The chip does L3: ID matching and call setup. Not available with an SCT3700.

- **TX:** set the IDs (0x50/0x51 or 0x7D/0x7E), FLC (0x76), then `05|78` DMR_CALL_START; end with `00|21`
  (the chip replies `17 0A`).
- **RX:** reports `7F`, `1B`, `7B`, `76`, `50/51/7D/7E`, then `27` CALL_MATCH.
- Groups: GROUP_ID with up to 15 entries (doc conflict: FID 0x29 or 0x36).

L2 mode (§8) is recommended: it gives the MCU full control over talkgroups, contacts and repeater
behaviour.

---

## 10. Codec setup via bypass (TYPE 0x40)

First set the address with `03 2E <addr>`. The chip prefixes that address and writes the payload over
I²C as-is.

- **WM8758B** (CODEC_SELECT 2): payload is one 16-bit register word, `[reg<<1 | d8][d7:0]`.
  Examples: `40 00 00` = reset; `40 6F 40` = R55 ← 0x040.
- **TLV320AIC3204** (CODEC_SELECT 1): payload is a sequence of `(reg, val)` pairs; reg 0 = page select.
  - `40 00 01 09 0C 00 00` = page 1, R9 = 0x0C (HP drivers off, line-outs on), back to page 0.
  - p1 R18 / R19 = line-out L / R gain = VCO / TCXO modulation levels.
- General I²C access (any device, with read-back): I2C_OPERATION 0x6A.
  - write `00|6A <dev> <reg> <n> <data…>`
  - read `20|6A <dev> <reg> <n>`

---

## 11. Other protocol classes (only if needed)

- **dPMR (TYPE 3, dPMR boot loader):**
  - IDs 0x50–0x53, M/V/F/E 0x54, HT/CI 0x57, CC 0x5C.
  - Easy-mode call control 0x20–0x25 with the `[M3 V2 F2 EP]` byte.
  - L2 frame commands 0x5F–0x62.
  - See the field table.
- **NXDN/DCR (TYPE 6)** `[TRAFFIC]`, undocumented:
  - `06|47 <opt> 00 00 00 00` call option (`82` NXDN, `42` DCR)
  - `06|77 <ran>`
  - data frames as `00|43 [prop][len u16][data]`
  - Same FIDs as DMR, protocol-specific meaning.

---

## 12. Flash programming (TYPE 4)

Field layout: `[FID][class][addr u16 LE][count u16 LE][16-bit words]`.

| FID | Command | Class byte |
|-----|---------|------------|
| 0x80 | PROGRAM_INSTRUCT | A8 (code) |
| 0x81 | PROGRAM_DATA | A7 (data) |
| 0x82 | PROGRAM_START | A3 |
| 0x83 | PROGRAM_MEMCFG | A5 |

- The vendor flasher uses code opcodes {80, 88, 8A, 8C} and data opcodes {81, 89, 8B, 8D}, chosen per
  Intel-HEX section.
- The header may be omitted for TYPE 4; the boot loader matches on the field code.
- Firmware images in the vendor package are Intel-HEX, sections at ≥ 0xF800, and look encrypted /
  high-entropy. Send them verbatim; nothing is decrypted host-side.
- **Recommendation: do not reflash the baseband from custom firmware.** Use the vendor image.

---

## 13. Unknowns and board-variant constants — make these configurable

Vendor per-board settings `[TRAFFIC]`:

| Board (baseband + codec + RF IC) | CARRIER_READY | CODEC_SELECT | CALL_OPTION o0 / o1 | MODEL_SEL (0x2B) |
|----------------------------------|---------------|--------------|---------------------|------------------|
| 3257 + WM8758 + RDA1847 | 01 | 02 | 71 / 00 | 50 |
| 3257/3926 + AIC3204 + SCT3700 | 02 | 31 or 01 | C1 or 71 / 80 | 30 |
| 3926 + AIC3204 + RDA1847 | 01 | 01 | 71 / 00 | 10 |

**This radio (D878UV, from the firmware RE in this repo's `OVERVIEW.md`):**
- RF IC = **AT1846S** (RDA1846 lineage; factory tag `"1846N"`), FM-demod audio into the codec, so the chip runs
  in **baseband mode, not IQ**. This matches the vendor's "RDA1847" rows, so CARRIER_READY is most likely `01`.
- Codec: referenced as TLV320AIC3204, written only through the baseband (TYPE 0x40 / I2C_OPERATION).
- HPI: **8-bit bus, 16-bit words sent MSB first**, i.e. packet bytes go out in order.
- The closest vendor row is "3926 + AIC3204 + RDA1847" (`01 / 01 / 71 00 / 10`). That is `[INFERRED]`.
- **Ground truth is the stock firmware's own calls:** `tools/sctfields.py` lists every `sct_set_<field>` call
  site with its values. Its field-length table is at 0x080DE48A.
- Fields the stock firmware uses that the 2015 doc lacks:
  - 0x40 / 0x44 / 0x48–0x4A / 0x58–0x5E: dPMR fields from the old vendor list (see the table).
  - 0x70: EQUALIZER_FILTER, which *is* in the doc.
  - 0x07 / 0x3B / 0x73: still unknown.

**Still unknown for the D878UV:**
- the exact READY / CODEC / OPTION / MODEL values (read them from the stock firmware, see above);
- MOD_GAIN / DEMOD_GAIN / DC_OFFSET calibration values;
- DMR_CALL_SLOT bit 4/5 semantics;
- whether easy mode works.

Obtain these from the stock firmware's `sct_set_*` call sites, from the radio's calibration data, or from a
logic-analyser capture of the stock init on the HPI bus. **MUST NOT** hard-code guesses.

---

## 14. Pitfalls checklist

- [ ] Pad odd-length packets with `00`, and do not count the pad in LEN.
- [ ] DMR fields go under TYPE `05`, not `08` (doc error).
- [ ] Match responses by FID; read responses may carry a different TYPE (`20` request → `23` response).
- [ ] Unsolicited `30` reports and `20 17 0A` can interleave with any response.
- [ ] `17 0A` means "sent", not an error. Wait for it before leaving TX.
- [ ] VOCODER_SEL takes up to 3 s; CODEC_SELECT takes 1 s.
- [ ] PARITY_ENABLE must be alone in its packet.
- [ ] A voice superframe is reported only once per call. Detect the end via the terminator or `1B 08`.
- [ ] Zero the CRC fields in DMR PDUs; the chip fills them.
- [ ] Re-label slot numbers if DMR_SLOT_FOUND reports "inverted".
- [ ] The wrong boot loader (dPMR vs DMR) silently rejects a whole protocol class.
- [ ] Treat the doc's lengths for BER_REPORT (10), DMR_CALL_START (4), DMR_OFFSET (9),
      DPMR_SEND_AD (1) and rate-¾ data (12) as wrong; the table here is already corrected.

---

## 15. Test vectors (verified byte-exact against vendor traffic or encoder)

| Description | Bytes |
|-------------|-------|
| WORK_MODE RX | `84 A9 61 00 04 00 18 01 00 00` |
| SPI_OPERATION (odd length, padded) | `84 A9 61 00 03 00 6D 01 C1 00` |
| WORK_MODE RX with parity | `84 A9 61 00 06 00 18 01 00 00 2F 30` |
| Two fields: CALL_START + CARRIER_READY | `84 A9 61 00 04 00 20 12 19 01` → echo `84 A9 61 00 02 00 19 00` |
| DMR_CALL_OPTION direct mode | `84 A9 61 00 06 05 79 81 00 00 00 00` → `84 A9 61 00 02 05 79 00` |
| DMR_CALL_SLOT TX TS1 | `84 A9 61 00 02 05 6F 81` |
| TX voice LC header, CC 13, all-call from ID 1 | `84 A9 61 00 0E 05 77 0D 43 01 09 00 00 00 FF FF FF 00 00 01` → `84 A9 61 00 01 20 43` |
| TX start superframes | `84 A9 61 00 0E 05 77 0D 43 11 09 00 00 00 FF FF FF 00 00 01` → `84 A9 61 00 01 20 43` |
| TX terminator | `84 A9 61 00 0C 05 43 02 09 00 00 00 FF FF FF 00 00 01` → `… 01 20 43`, then `84 A9 61 00 02 20 17 0A` |
| RX report: CC 13 + voice superframe | `84 A9 61 00 0E 30 77 0D 43 11 09 00 00 00 FF FF FF 00 00 01` → fields `{0x77:[0D]}`, `{0x43: prop=11 (voice, type 1) len=9 LC=00 00 00 FFFFFF 000001}` |
| RX report: slot found (BS sync, unverified) | `84 A9 61 00 02 30 7F 87` |
| RX report: NEW_EVENT sync | `84 A9 61 00 02 30 1B 04` (doc table: 04 = data sync; the doc's own example calls it voice sync — accept either 04 or 05 as "synced") |
| Query SW version (odd length, padded) | `84 A9 61 00 01 23 32 00` → `84 A9 61 00 0C 23 32 0A 56 32 2E 30 31 2E 30 31 50 46` ("V2.01.01PF") |
| Read RSSI | `84 A9 61 00 01 20 6C 00` → `84 A9 61 00 07 23 6C 00 3B 00 37 00 00` (WB = 0x3B → −78 dBm) |
| WM8758 R55 via codec bypass | `84 A9 61 00 02 40 6F 40` → `84 A9 61 00 02 40 17 00` |
