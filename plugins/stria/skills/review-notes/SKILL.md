---
name: review-notes
description: "Stria's known past-bug shapes and code-specific checks for each review domain. Shared phosphor-works reviewers read the file for their domain."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Stria review notes

Each file in this directory holds Stria-specific checks and past-bug shapes for one review domain. Shared `phosphor-works` reviewers read the matching file before auditing Stria code.

| Domain | File |
| --- | --- |
| C++23 compiler core: SoA pools, `StringPool` lifetimes, ownership checker and C11 emitter | `cpp-qt.md` |
| Build, tests, REUSE licensing, examples and documentation | `build.md` |

Read only the file for the domain of the review. Record new recurring bug shapes via `phosphor-works:record-lesson`.
