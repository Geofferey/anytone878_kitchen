# AnyTone AT-D878UV AI Firmware Kitchen

**Add features to your AnyTone 878 by describing them in plain English.**  
*(Waterfall spectrum scope, software APRS RX without Bluetooth, KISS TNC over USB, and whatever else you want to invent.)*

![The waterfall scope, APRS receive and TNC mode, captured from the radio's own screen](docs/img/demo.gif)

> **⚠️ Looking for a `.bin` file to download?**  
> **There isn't one here.** Because of copyright and the number of hardware variants, this repo does not distribute pre-built firmware. Instead, **it turns an AI coding tool (like Claude Code) into an expert AnyTone firmware engineer.** You feed it your stock AnyTone 4.00 firmware file, tell it which mods you want (or invent new ones), and it patches, compiles, and flashes the radio for you.

---

### Hey folks.
An actual human here, writing this with my fleshy phalanges. There are too many LLM-generated project summaries out there, and frankly it's a bit rude to expect humans to ingest so much flavourless "documentation".

* **What it is:** A complete reverse-engineering map, toolchain, and flashing harness for the AT-D878UV, formatted specifically so an AI agent can read it and safely modify the radio's firmware.
* **Why you don't need to know C or Ghidra:** The hard reverse-engineering work is already done and documented inside this repo. You just tell the AI what you want your radio to do, and it writes the assembly/C hooks, patches your stock firmware, and flashes it over the standard programming cable.
* **Why do it this way?** Instead of giving you one rigid custom firmware, this is a **firmware factory**. You can mix and match the ready-to-cook mods below, or ask the AI to build a completely custom feature just for your workflow.

---

### What You Can Build Out of the Box

Just tell your AI agent to apply any of these included mods to your firmware (details in [Features](docs/features.md)):

* **Waterfall Spectrum Scope:** Live RF spectrum waterfall right on the radio's screen, with tuning ability.
* **Software APRS Decoder:** Add APRS RX to *any* 878UV. No Bluetooth module required.
* **KISS TNC over USB:** Run APRS clients, packet BBS, or Winlink over your standard programming cable. Toggle it right from the main menu.
* **Knob Scroll for Menus:** Use the top channel knob to scroll menus just like the Up/Down keys.
* **Invent Your Own:** Ask the AI things like *"Change the low-battery warning threshold"* or *"Make P1 toggle scan,"* and watch it find the memory hooks and patch it.

**Bonus PC-driven toys** *(works with just the baseline debug firmware—nothing extra to flash)*:
* `tools/scope.py` — Full UHF waterfall right in your Linux terminal (a few seconds per sweep). It's no SDR, but it's free.
* `tools/txaudio.py` — Transmit a WAV file or text-to-speech straight from your PC over the data cable.

---

### What You Need

1. **Your AnyTone AT-D878UV** and the standard USB programming cable.
2. **A copy of the official AnyTone 4.00 firmware** (you provide your own stock file for your exact model).
3. **A Linux PC** (native or WSL/VM with USB passthrough).
4. **An AI coding agent** like **Claude Code** or **OpenAI Codex CLI** (use a good model).

*The radio's bootloader is never touched. If you ever want to go back, official stock firmware is always one flash away.*

---

### How to Use It

1. **Clone this repo** and open your terminal inside the folder.
2. **Drop your stock AnyTone 4.00 firmware file** (the vendor zip or extracted folder) into the folder.
3. **Start your AI agent** (e.g., run `claude` in the directory—it will automatically read `CLAUDE.md` and learn the radio's internals).
4. **Talk to it like a human:**
   * *"Back up my radio, then build and flash the baseline debug firmware using my 4.00 file."*
   * Once that's done, say: *"Apply the waterfall scope and knob-scroll mods, then flash my radio."*

The baseline debug firmware is band-unlocked (region 1) and adds the hooks the agent uses to talk to the radio. The first flash goes through the bootloader (hold PTT+PF3 when asked); after that, flashing is buttonless.

*(PS: If you hate AI and want to do it the old-fashioned way, the docs here are thorough enough to patch and flash manually. It's a slog, but totally doable.)*

---

### Where to Go Next

* **[Features & Usage](docs/features.md):** How to operate the waterfall scope, knob menus, and KISS TNC on the radio.
* **[Setup & Internals](docs/setup.md):** Install steps, safety rules, and how the memory-hooking harness works

### License
MIT ([LICENSE](LICENSE)), Copyright (c) 2026 MadCamel. The AnyTone firmware itself is not included and not covered: everyone uses their own copy.
