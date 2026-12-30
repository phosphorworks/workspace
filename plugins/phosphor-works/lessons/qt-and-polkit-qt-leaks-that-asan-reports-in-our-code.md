---
id: qt-and-polkit-qt-leaks-that-asan-reports-in-our-code
title: Three leaks that asan reports in our programs come from Qt and polkit-qt, so avoid the call
repos: [all]
domains: [cpp-qt, qml, test]
added: 2026-12-30
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

LeakSanitizer fails a Qt Quick or polkit test, and no code of the repository owns the leaked object. Do not add a
suppression, because each leak is also in the running program. phosphor-shell-libs#257 avoids all three.

- **An `Image` with a `data:` or network URL.** The report names `QQuickTextureFactory`, `QImage` and the thread data
  of `QQuickPixmapReader`, in some runs only. When the item changes or goes while the picture loads,
  `QQuickPixmapReader::networkRequestDone()` makes the texture factory and does not delete it (Qt 6.12.1). Use
  `SvgImages.url(svg)` of `Phosphor.Widgets` for an SVG text, and a file in a test. A local file has no such leak,
  also with `asynchronous: true`.
- **A `RectangularShadow`.** It makes its default material before it knows itself, so the material has no parent and
  stays after each shadow (Qt 6.11.0 and 6.12.1). Put a `ShadowMaterialOwner` of `Phosphor.Widgets` beside the shadow,
  as `ShellSurface.qml` does.
- **`PolkitQt1::Identity::toString()`.** It does not free the text of `polkit_identity_to_string()`. The constructor
  `UnixUserIdentity(uid_t)` keeps one reference too many. Call `polkit_identity_to_string()` and free the text with
  `g_free()`, as `polkitdecode.cpp` of phosphor-service-polkit does.

To tell such a leak from one of ours, run the Qt call alone in a small program with `-fsanitize=address`, and cancel
or delete the item at different moments. One clean run proves nothing for a leak in a thread.
