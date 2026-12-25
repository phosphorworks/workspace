---
id: a-soft-edge-mixes-the-background-into-a-thin-border
title: A soft edge of more than 0.5 px mixes the background into a 1 px border
repos: [Phosphor, phosphor-shader-packs]
domains: [shader, render]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The compositor gave the border pack a soft edge of 0.7 px. A border of 1 px then covered 89% of its pixel, and the
wallpaper showed through the rest (Phosphor#158). The same pull request fixed a second fault with a similar look. The
line color of the theme is translucent, so the border almost disappeared on a dark wallpaper in the light theme. For
that fault, draw the color over the surface of the window first.

A soft edge of 0.5 px fills the pixels of a straight edge on a pixel boundary, and round corners stay smooth. Test the
color of each pixel of a 1 px border, as `borderFillsItsPixelsOnAStraightEdge` does. Look at a border on a dark and on
a light wallpaper, because one of them can hide the fault.
