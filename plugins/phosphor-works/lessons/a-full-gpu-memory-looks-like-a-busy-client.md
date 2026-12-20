---
id: a-full-gpu-memory-looks-like-a-busy-client
title: When another process just filled the memory of the GPU, a client looks busy and drops frames
repos: [all]
domains: [perf, test, wayland]
added: 2026-12-19
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A profile showed Lambent at 3% CPU and 311 wake-ups per second in a window of 20 s of a nested session. mpv
dropped 218 frames in 26 s. No client was the cause. A local LLM server (`llama-server`, `ollama`) had loaded a
model of about 14.5 GiB on the 15.9 GiB GPU less than a minute before. `run-slot --exclusive` keeps other builds
away, not other users of the GPU. The search for a QML cause cost one session (workspace#157).

- The effect lasted from under 90 s to more than 3 minutes after the load. Every run more than about 3.5 minutes
  after a load was normal. The same model was still loaded then, and the LLM used 98% of the GPU. Loads of 11 to
  12 GiB did no harm. So a full memory or a busy GPU alone does not prove it. A second run 2 minutes later can
  agree with a disturbed first run.
- The best signs are the dropped frames of the video client and the context switches of the compositor. The
  switches rose from about 130 to 350 and more per second. The wake-ups of Lambent rose in some bad runs only.
- In an OpenGL client (radeonsi) the Mesa threads `<process>:cs0` or `<process>:gl0` take CPU. A `perf record` of
  `cycles:u` has almost no cycles in `cs0`, so its time is not user time. A Vulkan client has no such thread.
- A share of the user samples means nothing while the user CPU time is small. Compare the cycles of each thread
  with a good run before you name a library.
- Before you blame a client, read the journal of the LLM services for a model load in the minutes before.
- Record `mem_info_vram_used` and `mem_info_gtt_used` of the card in `/sys/class/drm` during the run. No saved run
  had them, so the cause in the driver stays a hypothesis. Heed the `run-slot: warning: GPU` line.
- One test on the integrated GPU, with its memory filled, did not show the effect.
