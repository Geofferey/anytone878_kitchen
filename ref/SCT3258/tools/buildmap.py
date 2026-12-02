#!/usr/bin/env python3
"""Cross-check the CT3258 packet-interface field table against all vendor traffic.

Single source of truth for the field summary is FIELDS below (transcribed from
docs/ref/CT3258_Packet_Interface.pdf (scripts/fetch_refs.sh), Table 1-5 + section 1.2, with corrections
noted in OPCODE_FIELD_MAP.md "Doc errata"). This script:
  1. mines every packet in examples/scripts/*.txt and examples/command-arrays/*.xml,
  2. classifies it by TYPE byte (write / read-req / write-ack / read-resp / indication / bypass),
  3. splits multi-field packets using the documented field lengths,
  4. regenerates the table between the GENERATED markers in ../OPCODE_FIELD_MAP.md,
  5. writes ../opcode_evidence.md (every distinct observed field instance + its source),
  6. prints undocumented FIDs and doc-vs-traffic length disagreements.
Run:  python3 -I buildmap.py      (stdlib only)
"""
import base64, collections, glob, os, re

RE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(RE, "OPCODE_FIELD_MAP.md")
EVID = os.path.join(RE, "opcode_evidence.md")
GUIDE = os.path.join(RE, "CT3258_DRIVER_GUIDE.md")

# fid: (name, doc packet types, total field length incl. FID or None=variable, access, layout)
# access: W write-only, RW readable, RWF readable near+far, IND chip->MCU report only
# Layout uses big-endian (MSB first) for all multi-byte values unless stated.
FIELDS = {
 0x01: ("CHAN_D", "0", None, "W", "[n][n bytes AMBE+2 bits; 36 B / 80 ms] (dPMR only)"),
 0x02: ("VOCODER_CMODE", "0", 2, "W", "bits {AMBE_COMP,0,0,0,NS,0,TD,AGC}; dflt 0x08"),
 0x05: ("AFC_CONFIG", "0", 3, "RW", "W:[s8 mixer offset Hz][rsvd]  R-req:[tc]  R-resp:[s8 offset Hz][rsvd]  (SCT3700 only)"),
 0x06: ("COMPANDER_CONFIG", "0", 8, "W", "[interval u8 (24k samples)][tx_ref u16][rx_ref u16][alpha u16]"),
 0x08: ("VOCODE_TONE", "0", None, "RW", "[cfg: b2 freq-present, b1 far, b0 on][tone 0x05-0x7A=n*31.25Hz, 0x80-0xA3 DTMF/KNOX/call-progress][amp s8 dB]([freq u16])"),
 0x0A: ("ANALOG_FEATURE", "0", 3, "W", "u16: b0 DTMF det, b1 DTMF after de-emph, b2 MSK, b3 compander (analog vocoder only)"),
 0x10: ("VOCODER_SEL", "0", 2, "W", "4=AMBE+2, 16=analog. Loads from flash: 1-3 s response"),
 0x12: ("VOCODER_INI", "0", 2, "W", "[0]"),
 0x14: ("CHIP_RESET", "0", 1, "W", "soft restart (=NMI), firmware not reloaded"),
 0x15: ("CHIP_LOWPWR", "0", 2, "W", "b5 pd ext vocoder, b4 pd codec, b3:0 mode 0 normal/3 periph off/4 idle/5 sleep(wake INT0)/6 halt(wake NMI)"),
 0x16: ("PARITY_ENABLE", "0", 2, "W", "0/1; must be the only field in its packet"),
 0x17: ("ACK_MESSAGE", "0", 2, "IND", "[code] see ACK codes; 0x0A = far-end send complete (not an error)"),
 0x18: ("WORK_MODE", "0", 4, "RW", "[mode: b7 2pt-mod off, b6 3700 cal loop, b3:0 0 idle/1 rx/2 tx/3 duplex][modem loop<<4 | audio loop][debug]"),
 0x19: ("CARRIER_READY", "0", 2, "W", "b2 mute on ID/CTCSS mismatch; b1:0 0 lost / 1 ready / 2 ready+inverted demod"),
 0x1A: ("PROCESS_MODE", "0", 2, "W", "2 L2, 3 easy (L3), 0x80 analog, 0x83 auto analog/dPMR; 0x82 seen in traffic"),
 0x1B: ("NEW_EVENT", "0", 2, "IND", "[event] 4 data sync, 5 voice sync, 8 sync lost, 12/13 carrier det/lost, 14 unsupported, 15 wrong vocoder"),
 0x1C: ("DEMOD_GAIN", "0", 3, "RW", "u16 Q.11 (2048 = 0 dB); 0 = auto"),
 0x1D: ("REPORT_FIELD", "0", 2, "W", "mask; DMR: b7 NEW_EVENT, b6 DMR_FLC, b5 CSBK, b0 SLOT_TYPE/EMB; dflt 0x70"),
 0x1E: ("BER_REPORT", "0", 2, "RW", "req:[dur s, 0=all]  resp:[valid][secs u16][errors u32][ppm u32] (12 B incl FID)"),
 0x1F: ("ANALOG_TONE", "0", 18, "W", "[ctrl: b7 to MOD port, b6:0 repeats 0 stop/127 inf][f11 f12 f21 f22 u16 Hz][a11..a22 u8 Q.6][len1 len2 u16 ms]"),
 0x20: ("CALL_START", "0", 2, "W", "[M2:0 V1:0 F1:0 EP] (dPMR easy mode); analog uses 0x12 in traffic"),
 0x21: ("CALL_STOP", "0", 1, "W", "ends dPMR/analog/DMR-easy call; chip sends 17 0A when done"),
 0x22: ("CONNECT", "0", 2, "W", "[MVFE] dPMR, HT=1"),
 0x23: ("DISCONNECT", "0", 2, "W", "[MVFE] dPMR, HT=2"),
 0x24: ("DPMR_ACK", "0", 2, "W", "[MVFE] dPMR, HT=3"),
 0x25: ("SYSTEM_INFO", "0", 2, "W", "[MVFE] dPMR, HT unchanged"),
 0x26: ("ANALOG_SUBAUDIO", "0", None, "RW", "[cfg: b7 DCS, b6 ext set, b5 neg pol, b4 blind, b3 auto-pol, b2:1 tail, b0 FOUND][code 1-108 | 255 arbitrary]([u16 0.1Hz or DCS hex][a1 u16][a2 u16])"),
 0x27: ("CALL_MATCH", "0", 2, "IND", "b7:4 group#, b3 CC mismatch, b2 reason, b1 group call, b0 called-ID mismatch"),
 0x28: ("ADDRESSING_MODE", "3", 2, "W", "b3:1 dial-mask len, b0 configured (BCD) addressing (dPMR)"),
 0x29: ("GROUP_ID", "3", 5, "RW", "dPMR: 7 BCD + group# nibble (4 B). DMR_GROUP_ID shares 0x29 per section 1.2.40 (5 B data)"),
 0x2A: ("SCRAMBLER_SEED", "0", None, "RW", "[type 0 off / 1 32-bit (dPMR) / 4 16-bit][seed 0/4/2 B]; types 2,3 (8/24 B) only in templates"),
 0x2B: ("MODEL_SEL", "?", 2, "W", "undocumented; MODEL_VAR 0x10/0x30/0x50 by HW variant"),
 0x2C: ("MOD_GAIN", "0", 3, "RW", "u16 Q.11 (2048 = 0 dB)"),
 0x2D: ("CODEC_SELECT", "0", 2, "W", "1 TLV320AIC3204, 2 WM8758B, 3 ES8338; 0x31 seen for SCT3700 variants. ~1 s response"),
 0x2E: ("SET_I2C_ADDRESS", "0", 2, "W", "8-bit codec write address, dflt 0x34 (WM8758)"),
 0x2F: ("SYNC_MISS_COUNT", "0", 2, "W", "0-254 misses before NEW_EVENT 8; 255 never (dflt)"),
 0x30: ("Q_PRO_STR", "0", 1, "R", "resp:[n][ascii] e.g. 'CT3258F'"),
 0x31: ("Q_HW_VER", "0", 1, "R", "resp:[n][ascii]"),
 0x32: ("Q_SW_VER", "0", 1, "R", "resp:[n][ascii] e.g. 'V2.01.01PF'"),
 0x33: ("Q_CID_SN", "0", 1, "R", "resp:[customer 3 B BCD][serial 5 B BCD]"),
 0x36: ("DMR_GROUP_ID", "5", 6, "RW", "8 BCD + group# (table says 0x36, section says 0x29 - unverified)"),
 0x39: ("DC_OFFSET", "0", 13, "RW", "[adcL adcR dacL dacR s16][dac gainL gainR u16 Q.11]; R(3700): req [tc] resp [dcL dcR ampL ampR u16][IQ energy u32][ratio u8]"),
 0x3C: ("ANALOG_CONFIG", "0", 12, "W", "[mode bits][tx pre-limiter Q.11][tx post Q.12][CTCSS Q.12][DCS Q.12][rx vol Q.11]"),
 0x3D: ("CTC_PARAM", "0", 23, "W", "CTCSS thresholds + 55 Hz tail cfg (doc). Templates use 0x3D as VOX_ENERGY [u16] - conflict"),
 0x3E: ("VOCODER_IO_SET", "0", 2, "W", "b6 mod-in MCU, b5:4 enc-out, b3 dec-in MCU, b2 demod-out MCU (dPMR record/playback)"),
 0x3F: ("READ_MEM", "?", None, "R", "undocumented; template 20 3F 53 1E"),
 0x41: ("MODOUT_CONFIG", "0", 6, "W", "[s8 LOR-vs-LOL delay, 10.4 us steps, +-40][4 rsvd]"),
 0x42: ("IQCOMP_COEF", "0", 10, "RW", "[mode b6 rx-cal b2 tx-cal][rx amp][rx phi][tx amp][tx phi] u16 Q.14 (SCT3700)"),
 0x43: ("DIGC_DATA_FRAME", "0,3,5", None, "RWF", "[prop][n][n bytes]. DMR prop: b4 voice burst, b3:0 data type; dPMR prop: b7 valid, b6 last, b5 FEC err, b3:0 type"),
 0x46: ("DPMR_PREAMBLE_LENGTH", "0,3", 3, "W", "[extra preamble x20 ms][silence x20 ms]"),
 0x47: ("DPMR_CALL_OPTION", "3", 6, "W", "[b7 slot timing, b6 SQ, b5 IQ-rx, b4 RF ctl, b3:0 PS headers][b7 IQ-tx, b6 wrong-vocoder rpt, b5:0 voice delay x40ms][b7 rpt 1B09/1B0A][2 rsvd]. Also NXDN option under TYPE 6"),
 0x4B: ("DPMR_END_UE", "3", 4, "RWF", "[ET2 ARQ2 WAIT4][STATUS5 000][0]"),
 0x4C: ("DIGC_FS1", "3", 7, "RWF", "6 B pattern; with WORK_MODE debug 2 = 4FSK test pattern (DMR too)"),
 0x50: ("DIGC_CALLED_ID_BIN", "3,5", 4, "RWF", "u24"),
 0x51: ("DIGC_OWN_ID_BIN", "3,5", 4, "RWF", "u24"),
 0x52: ("DPMR_CALLED_ID_BCD", "3", 5, "RWF", "7 BCD digits + pad nibble; 0xF = undialled"),
 0x53: ("DPMR_OWN_ID_BCD", "3", 5, "RWF", "7 BCD digits + pad nibble"),
 0x54: ("DPMR_M_V_F_E", "3", 2, "RWF", "[M2:0 V1:0 F1:0 EP]"),
 0x55: ("DPMR_PROTOCOL_OPTION", "3", 2, "W", "b7 TS102658, b6 NDR, b5 mode3, b4 maint rpt, b1 new all-call map, b0 12.5 kHz"),
 0x56: ("DPMR_SLD", "3", 4, "RWF", "18-bit slow data, left-aligned"),
 0x57: ("DPMR_HT_CI_PM", "3", 3, "RWF", "[HT4 CI10:7][CI6:0 PM]"),
 0x5A: ("DPMR_CI", "3", 3, "IND", "[CI10:3][CI2:0 00000]"),
 0x5C: ("DPMR_CC", "3", 4, "RWF", "24-bit dibit colour code"),
 0x5F: ("DPMR_SEND_SF", "3", 1, "W", "send superframe"),
 0x60: ("DPMR_SEND_HEADER", "3", 1, "W", "send header frame"),
 0x61: ("DPMR_SEND_END", "3", 1, "W", "send end frame"),
 0x62: ("DPMR_SEND_AD", "3", 2, "W", "[MVFE] appended data (TS 102 658). Table says len 1, section shows 2"),
 0x68: ("DIGI_MIC_GAIN", "0", 3, "W", "u16 Q.11, digital mode only"),
 0x69: ("DIGI_SPEAKER_GAIN", "0", 3, "W", "u16 Q.11, digital mode only"),
 0x6A: ("I2C_OPERATION", "0", None, "RW", "W:[dev][reg][n][n bytes]  R-req:[dev][reg][n]  R-resp:[n bytes]"),
 0x6B: ("MISC_GAIN", "0", 13, "W", "[IQ tx][IQ rx][CTCSS/DCS rx][cal freq] u16 Q.11 [DC cfg b1 en b0 manual][3 rsvd]"),
 0x6C: ("SQ_LEVEL", "0", 13, "RW", "W:[gain adj s8][ext LNA][forced RF gain][OOBE intv][OOBE hiD loD hiA loA u16]  R-resp:[NB+137][WB+137][OOBE u16][inband u16]"),
 0x6D: ("SPI_OPERATION", "0", 3, "W", "[reg][val] to SCT3700"),
 0x6E: ("DMR_SLC", "5", 5, "IND", "28-bit short LC (from BS)"),
 0x6F: ("DMR_CALL_SLOT", "5", 2, "W", "b7 tx call, b6 update TX timing from RX, b5? direct TDMA, b3:0 0 any/1/2/3 both(rx)"),
 0x70: ("EQUALIZER_FILTER", "0", 12, "W", "[b5 TX, b4 en, b3:0 filter 1-3][a1 a2 b0 b1 b2 Q.14] biquad @24 kHz"),
 0x76: ("DMR_FLC", "5", 4, "RW", "[PF REV FLCO6][FID][service options]"),
 0x77: ("DMR_CC", "5", 2, "RW", "colour code 0-15. Under TYPE 6 = NXDN RAN/SR"),
 0x78: ("DMR_CALL_START", "5", 1, "W", "easy mode / analog TX start (table says len 4; section+traffic say 1)"),
 0x79: ("DMR_CALL_OPTION", "5", 6, "W", "[b7 random fill, b6 SQ, b5 IQ-rx, b4 RF ctl, b3 3700 slot TX, b2 RF_TIMING in rx, b1:0 0 BS/1 direct/2 direct+rev][b7 IQ-tx, b5:0 voice delay][b7:4 CACH verify, b3:0 LC hdr repeats][report-repeat mask][rsvd]"),
 0x7A: ("DMR_OFFSET", "5", 5, "W", "[s16 offset x41.7us][u16 pulse length x41.7us] (table says 9)"),
 0x7B: ("DMR_SLOT_TYPE", "5", 2, "IND", "[CC4][data type4]"),
 0x7C: ("DMR_EMB", "5", 2, "IND", "[CC4][PI][LCSS2][rsvd]"),
 0x7D: ("DMR_CALLED_ID_BCD", "5", 5, "RWF", "8 BCD digits, K1 in 0..1, max 16777016; 0xA = wildcard"),
 0x7E: ("DMR_OWN_ID_BCD", "5", 5, "RWF", "8 BCD digits"),
 0x7F: ("DMR_SLOT_FOUND", "5", 2, "IND", "b7 BS sync, b6 verified, b5 inverted, b3 AT busy, b2 TC, b1:0 LCSS | MS sync type"),
 # --- undocumented, from templates (dPMR fields of the older CommandFormatList.txt) ---
 0x40: ("DPMR_CCH", "3", 11, "RWF", "old doc: [frame# 0-3][9 B CCH]"),
 0x44: ("DPMR_CCH_UE", "3", 8, "RWF", "old doc: [frame#][6 B]"),
 0x48: ("DPMR_HI", "3", 16, "RWF", "old doc: 120-bit header info"),
 0x49: ("DPMR_HI_UE", "3", 10, "RWF", "old doc: 72-bit un-encoded HI"),
 0x4A: ("DPMR_END", "3", 6, "RWF", "old doc: 72-bit END"),
 0x4D: ("DPMR_FS2", "3", 4, "RWF", "old doc"),
 0x4E: ("DPMR_FS3", "3", 4, "RWF", "old doc"),
 0x4F: ("DPMR_FS4", "3", 7, "RWF", "old doc"),
 0x58: ("DPMR_ET", "3", 2, "RWF", "templates only"),
 0x59: ("DPMR_HT", "3", 2, "RWF", "templates only"),
 0x5B: ("DPMR_STAT", "3", 2, "RWF", "old doc: 5-bit status"),
 0x5D: ("DPMR_ARQ", "3", 2, "RWF", "templates only"),
 0x5E: ("DPMR_WAIT", "3", 2, "RWF", "templates only"),
 0x90: ("FLASH_HEAD", "0", 7, "RW", "user-flash ops, templates only"),
 0x91: ("FLASH_DATA", "0", None, "W", "templates only"),
 0x92: ("FLASH_START", "3", 3, "RW", "templates only"),
 0x93: ("FLASH_CTRL", "3", 2, "W", "01 init / 00 end; templates only"),
 0x94: ("FLASH_RW", "3", None, "RW", "[addr hi][addr lo? 3 B][n] (+n data on write); templates only"),
}
# program packets (TYPE 4) use their own FID space
PROGRAM = {0x80: "PROGRAM_INSTRUCT", 0x81: "PROGRAM_DATA", 0x82: "PROGRAM_START", 0x83: "PROGRAM_MEMCFG"}

def var_len(fid, d, kind):
    """Total field length incl. FID for variable fields; None if it can't be determined."""
    try:
        if fid == 0x43:
            if kind == "write16": return 4 + (d[1] << 8 | d[2])   # NXDN/DCR under TYPE 0: 16-bit length
            return 3 + d[1]
        if fid == 0x01: return 2 + d[0]
        if fid == 0x08: return 6 if d[0] & 4 else 4
        if fid == 0x2A: return {0: 2, 1: 6, 4: 4, 2: 10, 3: 26}.get(d[0])
        if fid == 0x26:
            if kind == "ind" or d[1] != 255: return 3
            return 5 if d[0] & 0x80 else 9
        if fid == 0x6A: return 4 + d[2] if kind != "rreq" else 4
        if fid in (0x30, 0x31, 0x32) and kind in ("rresp",): return 2 + d[0]
    except IndexError:
        return None
    return None

def field_len(fid, d, kind):
    f = FIELDS.get(fid)
    if kind == "rreq": return None
    if fid == 0x1E and kind == "rresp": return 12
    if fid == 0x6C and kind == "rresp": return 7
    if fid in (0x30, 0x31, 0x32, 0x33) and kind == "rresp":
        return 9 if fid == 0x33 else var_len(fid, d, kind)
    if f and f[2] is not None: return f[2]
    return var_len(fid, d, kind)

def classify(t, sent):
    if t & 0x80: return "ambe"
    if t & 0x40: return "codec"
    if (t & 0x0F) == 4: return "prog"
    rd, far = t & 0x20, t & 0x10
    if sent: return "rreq" if rd else "write"
    if t == 0x30: return "ind"
    if rd: return "rresp"
    return "wack"

# ---------- packet sources ----------
def frames_from_hex(hx):
    b = bytes.fromhex(hx)
    if b[:2] == b"\x84\xa9": b = b[2:]
    if len(b) < 5 or b[0] != 0x61: return None
    return b

pkts = []  # (sent, bytes, source)
def add(sent, hx, src):
    try: b = frames_from_hex(hx)
    except ValueError: return
    if b: pkts.append((sent, b, src))

for f in sorted(glob.glob(os.path.join(RE, "examples", "scripts", "*.txt"))):
    if "CommandFormat" in f: continue
    cur, bn = "?", os.path.basename(f)[:-4]
    for ln in open(f, encoding="latin1"):
        s = ln.strip().lstrip("/").strip()
        m = re.match(r"Command\s*ID:\s*(.+)", s, re.I)
        if m: cur = m.group(1).split("//")[0].strip(); continue
        m = re.match(r"\*?(Send|Receive)\s*(?:command|data)\s*:\s*([0-9A-Fa-f ]+)$", s, re.I)
        if m: add(m.group(1).lower() == "send", m.group(2).replace(" ", ""), f"{bn}:{cur}")

for f in sorted(glob.glob(os.path.join(RE, "examples", "command-arrays", "*.xml"))):
    x = open(f, encoding="latin1").read()
    b64 = {m.group(1): m.group(2) for m in re.finditer(r'id="(ref-\d+)"[^>]*base64">\s*([A-Za-z0-9+/=]*)', x)}
    tag = os.path.basename(f)[:-4].replace("CommandArray", "CA")
    for blk in re.findall(r'<a1:CommandInfo id="ref-\d+".*?</a1:CommandInfo>', x, re.S):
        nm = re.search(r"<_commandID[^>]*>([^<]*)</_commandID>", blk)
        nm = nm.group(1).replace("&#38;", "&") if nm else "?"
        for key, sent in (("_writeCommand", True), ("_readCommand", False)):
            r = re.search(key + r' href="#(ref-\d+)"', blk)
            if r and b64.get(r.group(1)):
                hx = base64.b64decode(b64[r.group(1)]).hex()
                for part in re.split(r"(?=84a961)", hx):   # Q_PRO_H_S packs several packets
                    if part: add(sent, part, f"{tag}:{nm}")

# ---------- analysis ----------
ev = collections.defaultdict(lambda: collections.defaultdict(set))  # fid -> (kind,type,datahex) -> sources
seen_types = collections.defaultdict(set)
seen_lens = collections.defaultdict(collections.Counter)
problems, undocumented = [], collections.defaultdict(set)
for sent, b, src in pkts:
    L = (b[1] << 8) | b[2]; t = b[3]; body = b[4:]
    kind = classify(t, sent)
    if len(body) < L: problems.append(f"truncated  {src}: LEN={L} body={len(body)}  {b.hex()}"); continue
    extra = body[L:]; body = body[:L]
    if extra and kind != "prog" and not (len(extra) == 1 and extra[0] == 0 and (3 + 3 + L) % 2 == 1):
        problems.append(f"trailing   {src}: {len(extra)} byte(s) past LEN  {b.hex()}")
    if kind in ("ambe", "codec", "prog"):
        key = {"ambe": "AMBE", "codec": "CODEC", "prog": "PROG"}[kind]
        ev[key][(kind, t, body.hex())].add(src); continue
    i = 0
    while i < len(body):
        fid = body[i]; d = body[i + 1:]
        if kind in ("wack", "rreq", "rresp"):
            n = len(body) - i                        # echo / read: one field per packet
        elif fid == 0x17:
            n = 2
        else:
            k = "write16" if (fid == 0x43 and kind == "write" and (t & 0x0F) == 0) else kind
            n = field_len(fid, d, k) or (len(body) - i)
        n = min(n, len(body) - i)
        fd = body[i:i + n]
        if fid not in FIELDS: undocumented[fid].add(src)
        seen_types[fid].add(t)
        if kind in ("write", "ind"): seen_lens[fid][n] += 1
        ev[fid][(kind, t, fd[1:].hex())].add(src)
        if kind in ("write", "ind") and FIELDS.get(fid, (0, 0, None))[2] not in (None, n) and fid != 0x17:
            problems.append(f"len≠doc    {src}: FID {fid:02X} {FIELDS[fid][0]} doc={FIELDS[fid][2]} got={n}  {b.hex()}")
        i += n

# ---------- regenerate spec table ----------
rows = ["| FID | Name | TYPE (doc) | TYPE seen | Len | Access | Layout (data bytes after FID) | Obs |",
        "|-----|------|-----------|-----------|-----|--------|-------------------------------|-----|"]
for fid in sorted(FIELDS):
    nm, ty, ln, acc, lay = FIELDS[fid]
    ts = ",".join(f"{t:02X}" for t in sorted(seen_types.get(fid, ()))) or "—"
    nobs = sum(len(v) for k, v in ev[fid].items())
    lens = seen_lens.get(fid)
    lflag = " ⚠" if lens and ln is not None and set(lens) - {ln} else ""
    rows.append(f"| {fid:02X} | {nm} | {ty} | {ts} | {ln if ln else 'var'}{lflag} | {acc} | {lay.replace('|', '¦')} | {nobs} |")
block = "\n".join(rows)
def inject(path, marker, text):
    s = open(path, encoding="utf-8").read()
    s, n = re.subn(rf"(<!-- GENERATED:{marker} -->\n).*?(<!-- /GENERATED:{marker} -->)",
                   lambda m: m.group(1) + text + "\n" + m.group(2), s, flags=re.S)
    if n != 1: raise SystemExit(f"GENERATED:{marker} markers not found in {path}")
    open(path, "w", encoding="utf-8").write(s)

inject(SPEC, "fields", block)

# compact, provenance-free table for the standalone driver guide
SRC_TAG = lambda lay: "TRAFFIC" if ("templates" in lay or "old doc" in lay or "undocumented" in lay) else "DOC"
drows = ["| FID | Name | TYPE | Len | Access | Src | Data layout (after FID) |",
         "|-----|------|------|-----|--------|-----|-------------------------|"]
for fid in sorted(FIELDS):
    nm, ty, ln, acc, lay = FIELDS[fid]
    drows.append(f"| 0x{fid:02X} | {nm} | {ty} | {ln if ln else 'var'} | {acc} | {SRC_TAG(lay)} | {lay.replace('|', '¦')} |")
if os.path.exists(GUIDE): inject(GUIDE, "driver-fields", "\n".join(drows))

# ---------- evidence file ----------
out = ["# Observed traffic per field (generated by tools/buildmap.py — do not edit)", "",
       "kind: write=MCU→chip write, rreq=read request, wack=write echo (FID+status), rresp=read response,",
       "ind=unsolicited chip report (TYPE 0x30). Data shown after the FID. Sources: `script:CommandID` or `CA*:name`.", ""]
for fid in sorted(ev, key=lambda k: (isinstance(k, str), k)):
    title = fid if isinstance(fid, str) else f"0x{fid:02X} {FIELDS.get(fid, ('UNDOCUMENTED',))[0]}"
    out.append(f"## {title}")
    for (kind, t, dh), srcs in sorted(ev[fid].items()):
        s = sorted(srcs)
        out.append(f"- `{kind:5s} T={t:02X} {dh or '∅'}` — {', '.join(s[:4])}{f' (+{len(s)-4})' if len(s) > 4 else ''}")
    out.append("")
open(EVID, "w", encoding="utf-8").write("\n".join(out))

print(f"packets: {len(pkts)}  fields documented: {len(FIELDS)}  FIDs observed: {len([k for k in ev if isinstance(k, int)])}")
if undocumented:
    print("\nUNDOCUMENTED FIDs:")
    for fid, s in sorted(undocumented.items()): print(f"  0x{fid:02X}: {', '.join(sorted(s)[:5])}")
print(f"\nPROBLEMS ({len(problems)}):")
for p in sorted(set(problems)): print("  " + p[:200])
