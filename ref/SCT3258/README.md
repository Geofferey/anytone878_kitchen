# SCT3258 / CT3258 DMR baseband — host protocol reference

The D878UV's DMR baseband (SICOMM CT3258/SCT3258TD, AMBE+2 inside) is controlled entirely by packets over
HPI. This folder is everything needed to drive it.

| File | What it is |
|------|------------|
| `CT3258_DRIVER_GUIDE.md` | **Start here.** Self-contained driver guide for firmware engineers and LLMs: MUST rules, framing encoder/parser, transaction model, DMR L2 RX/TX state machines, field table, D878-specific facts, pitfalls, test vectors |
| `OPCODE_FIELD_MAP.md` | Full spec with provenance: every field, doc errata, undocumented fields, hardware variants, open questions |
| `opcode_evidence.md` | Generated: every field instance seen in vendor traffic, with the script/template it came from |
| `examples/scripts/` | Vendor test scripts: real `Send`/`Receive` byte pairs for DMR/dPMR/NXDN/DCR/analog calls, BER, calibration, codec setup. `VAR_SET.txt` = per-board constants. Header comment = the script DSL |
| `examples/command-arrays/` | Vendor `CommandInfo[]` template sets (SOAP XML; write/read bytes base64): base set + per-mode subsets (TI codec, Wolfson codec, DMR/call control, easy mode) |
| `examples/CommandFormatList.txt` | Old vendor field list. **Partly wrong** (0x20–0x22); kept for dPMR fields the 2015 doc dropped |
| `tools/buildmap.py` | Cross-checks every example packet against the field table. Regenerates the tables in both `.md` files and `opcode_evidence.md` |

The `examples/` files are vendor material (AnyTone/SICOMM), unpacked from the `SetupSCT_PORT_v1_4_0_1.msi`
baseband-update tool. Byte-identical `__N` duplicates were dropped.

The primary source, *Packet Interface of CT3258* v1.0 (2015), is not committed. Run `scripts/fetch_refs.sh`
to get `docs/ref/CT3258_Packet_Interface.pdf` and its text copy `docs/ref/sct3258_packet_interface.txt`.

## Trust order

When sources disagree: **vendor traffic** (`examples/scripts`) > **2015 PDF** > **templates**
(`command-arrays`; some `read=` captures are stale) > `CommandFormatList.txt`. The PDF has real errors,
listed in `OPCODE_FIELD_MAP.md` §9. `buildmap.py` prints any packet whose length disagrees with the field
table. The ones left are all explained there; a new one means something to look at.

## Regenerate

```sh
python3 -I tools/buildmap.py     # stdlib only; edit FIELDS in buildmap.py, never the generated tables
```

## Findings from the vendor update package (not protocol, but settled)

- **Core:** the baseband core is a proprietary 16-bit DSP, not ARM/MIPS (internal name SCT3252; HPI boot
  of a 1024-word loader). No disassembler exists for it.
- **Firmware images:** the `.hex` images (Intel-HEX, sections BootLoader / System / Modem / Vocoder1–7 /
  User2–3 at ≥ 0xF800) have ≈ 8 bits/byte entropy. The PC flasher sends them **verbatim**: there is no
  host-side crypto or compression, so any scrambling happens on-chip.
- **Flashing:** uses TYPE-4 program packets `[80–83][class A8/A7/A3/A5][addr u16 LE][count u16 LE][words]`.
  Don't reflash the baseband from custom firmware.
