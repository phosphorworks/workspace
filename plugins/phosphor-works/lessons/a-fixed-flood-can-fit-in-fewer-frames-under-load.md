---
id: a-fixed-flood-can-fit-in-fewer-frames-under-load
title: A test that expects a fixed amount of output to take many frames fails under load
repos: [Afterglow]
domains: [test, terminal]
added: 2026-12-16
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Afterglow's `Mux.MuxAttach.NoChangeIsLostWhileTheCreditIsOut` failed once in a full ctest run: the title and the
bell of a flood's tail reached the window while the frame credit (`Attach::FrameCredit`) was expected to hold them.
The test assumed that 5000 lines take more than 8 frames. On a loaded machine the daemon read all of them within
the credit, and a frame inside the credit carried the tail, which is correct. Do not size output to outlast a limit.
Flood until a stop file exists, wait for the state that the test can observe (the window owes the credit of
`Attach::FrameCredit` frames), and only then make the stop file (`floodHoldingCredit` in `mux/tests/AttachTest.cpp`).
It failed in 2 of 20 runs with `taskset -c 0` and 3 busy loops on CPU 0, and passed alone.
