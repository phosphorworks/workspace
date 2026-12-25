---
id: a-new-qml-import-needs-a-storybook-stub
title: A new service import in a shell module breaks its story until the storybook has a stub
repos: [design-language, phosphor-shell-libs]
domains: [qml, storybook]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The storybook of design-language shows the shipped modules of phosphor-shell-libs, but it links no service. It has
stubs in `storybook/phosphor_stubs.h` and `.cpp`. `PanelVolume` got an import of `Phosphor.Service.PipeWire`. After
the pin move, the volume slider in the story of the bar did not load (design-language commit b217d2d). The battery
service had needed a stub the day before (commit 8030a58).

A new import of a `Phosphor.Service` module in a shell module needs a stub in the storybook. Add the stub in the pull
request that moves the pin. Open the stories in `04-Shipped` after each pin move.
