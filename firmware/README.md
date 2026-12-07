# firmware/

Put your own copy of the stock AnyTone firmware here. It is **not** distributed with this repo.

    python3 scripts/get_firmware.py <the vendor .zip or an extracted folder>

copies and hash-checks the files the harness is built against:

| Model | Files | Package |
|---|---|---|
| AT-D878UV | `D878UV_V4.00_20250725.CDD/.CDI/.spi` | D878UV V4.00 (2025-07-25) |
| AT-D878UVII | `D878UVII_V4.00_20250725.CDD/.CDI/.spi` | D878UVII V4.00 (2025-07-25) |

The packages come from the AnyTone distributors' download pages (e.g. BridgeCom's AnyTone 878
support pages). Every address in `annotations/` and every patch targets these exact builds; other
versions are rejected by hash.

## Accessory firmware (optional, not hash-checked)

Nothing in the harness needs these, and `get_firmware.py` ignores them, but they are what
`docs/aprs.md` "The BHT board and its Bluetooth chip" was reverse engineered from. Drop them here if
you have them:

| File | What it is |
|---|---|
| `BHT_BOARD_H_V2.00_*.CDD/.CDI/.spi` | BHT APRS board, HT variant — `APRS_REC_HT.bin`, Cortex-M at 0x2000 |
| `BHT_BOARD_V2.00_M_*.CDD/.CDI/.spi` | same board, M variant — `APRS_REC.bin` |
| `B707_Audio_AGHF_*.bin` | the board's Broadcom Bluetooth/audio chip, Audio Gateway + Hands-Free |
| `OTA _New tool_*.apk` | vendor Android app that flashes the chip over BLE GATT |

They are vendor material like the radio firmware, so they are git-ignored too.
