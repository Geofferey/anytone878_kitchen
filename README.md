# AnyTone AT-D878UV custom firmware kitchen

**Your radio, your firmware.** Add features AnyTone never shipped.

![The waterfall scope, APRS receive and TNC mode, captured from the radio's own screen](docs/img/demo.gif)

Hey folks. An actual human here, writing this with my fleshy phalanges. There are too many LLM
generated project summaries out there. They are difficult to read and frankly it's a bit rude
to expect humans to ingest so much flavourless "documentation". Here's what you need to know:

- This repo is designed to be used with an agent like Claude Code or Codex. Use a good model. Use Linux.
- The idea is that you can point your agent at this repo, plug your radio into your PC and vibe code to your heart's content.
- You should be able to customize and modify firmware without any reverse engineering experience. The difficult bits have been done.

#### Why does this require an AI agent? 
I'm not gatekeeping here, quite the opposite. Rather than provide custom software I believe it's better to provide the community with
a *software factory*(kitchen) that allows everyone, regardless of skill level, to easily develop and utilize their own customizations.
Honestly, the way things are going, this kitchen method could very well could be the future of small OSS projects.

#### Getting started
Once you've plugged this into an agent, the first step is to backup your existing firmware. The second step is to
provide your agent a copy of the Anytone 4.00 firmware, then build and flash the baseline debug firmware. This firmware
has a band-unlocked region 1 and extra functionality to allow the agent to work with the radio.

You can then ask the agent to apply and flash the modifications included in this package, or start developing your own.
Just describe what you want.

Included modifications: (See [Features](docs/features.md)) 
- Software APRS decoder. Add APRS RX to any 878UV, no bluetooth module required.
- Waterfall spectrum scope with tuning ability.
- Knob scrolls the menus, like Up/Down.
- KISS TNC over the USB cable: APRS clients, packet BBS, Winlink. Turn it on from the main menu.

Fun toys that run on your PC and drive the radio over the USB cable (baseline debug firmware, nothing else to flash):
- `tools/scope.py` Waterfall right in your terminal, full UHF in a few seconds a sweep. It's no SDR, but it's free.
- `tools/txaudio.py` transmits a WAV file or text-to-speech straight from your PC using only the data cable.

PS: The documentation SHOULD be sufficient to modify, patch, and flash custom firmware manually.
It's a bit of a slog but it's entirely doable.

#### What you need
A Linux PC, the AnyTone programming cable, your radio and a LLM coding agent. The bootloader is never
touched, so the stock firmware is always one flash away.

#### Where to go next
- [Features](docs/features.md): how to use the waterfall scope, the knob menus and the KISS TNC.
- [Setup and internals](docs/setup.md): install, build, flash, safety, and how the harness works.
  Point your agent at it, or at `CLAUDE.md`, which it'll read on its own.

#### License
MIT ([LICENSE](LICENSE)), Copyright (c) 2026 MadCamel. The AnyTone firmware itself is not included and
not covered: everyone uses their own copy.
