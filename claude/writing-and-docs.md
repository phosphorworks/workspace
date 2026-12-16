<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Writing and document rules

This page holds the full controlled-English and document-shape rules for every phosphor-works repository.

## Writing

Write all text in controlled English, after the principles of
[ASD-STE100, Issue 9](https://www.asd-ste100.org/assets/files/ASD-STE100_ISSUE9.pdf). These rules do not claim full
compliance with the standard's dictionary.

All text means every text in a repository and around it:

- User-facing text: UI strings, setting descriptions, pack and data metadata, `.desktop` files, AppStream metadata,
  package descriptions, CHANGELOG entries and documentation.
- Developer text: READMEs, `docs/`, CLAUDE.md files, code comments and log messages.
- The Claude Code plugins: skills, agents, review notes and lessons.
- Commit messages and pull request descriptions.

Text that is not ours keeps its words: code, commands, paths and identifiers, quotations, and the names and messages
of other projects. A machine check covers user-facing text where a repository has one. Review covers the rest. Every
README and `docs/` page follows these rules and the standard shape below. When a change edits other text that breaks
a rule, correct it in the same change.

### Sentences and procedures

- Use active voice and present tense where possible.
- Give each term one meaning, and use the same term for the same item.
- Use American spelling.
- Keep a procedural sentence to 20 words or fewer, and a descriptive sentence to 25 words or fewer.
- Give one instruction in each numbered step.
- State the condition before the instruction when the condition affects the action.
- Separate actions from their expected results.
- Use tables for fields, choices, limits and comparisons.
- State limits with units, and say what happens at the limit.
- Keep code, commands, paths, option names and API identifiers exactly as they are.

### Punctuation and style

- Do not join clauses with an em dash or a semicolon. Do not use a spaced hyphen as a dash.
- Do not use a colon for effect ("Label: payload"). Real field labels are correct.
- Do not use rule-of-three lists or "not just X, but Y" for effect.

Technical terms can stay when ordinary words would lose precision (for example Luau, QRhi, Wayland, layer-shell,
shader, pane). Explain a new term at its first use when the reader needs it.

## Documents

Every README and every page in `docs/` uses one of the shapes below. `tools/sync --check` reports a page whose `##`
sections are missing, unknown or out of order.

Each page starts with the two SPDX lines as HTML comments, then the `#` title, then one paragraph with no heading.
For a README, the paragraph says what the product or library is for. For a `docs/` page, it says what the page tells
and who reads it. Headings use sentence case. A `##` heading names a subject ("Sockets") or, for a procedure, an
action ("Install a pack").

| Page | Sections, in this order (optional ones in brackets) |
| --- | --- |
| App README (an app repository's `README.md`) | `Features`, `Install`, `Build`, [`Documentation`], `Contributing`, `License` |
| Collection README (a library repository's `README.md`) | `Libraries`, `Build`, `Use from an app`, `Contributing`, `License` |
| Library README (`libs/<library>/README.md`) | `Responsibility`, `Key types`, `Use`, [topic sections], [`Design notes`], `Dependencies`, [`See also`] |
| Other README (any other `README.md`: a repository of data or tools, an example, a tool directory) | [`Contents`], [`Use`], [topic sections], [`Contributing`], [`License`] |
| Documentation index (`docs/README.md`) | `Pages` |
| `docs/` page (every other page in `docs/`) | topic sections, [`Limits`], [`Troubleshooting`], [`See also`] |

- A README holds the purpose, the main features, the shortest build and install steps, and links. Procedures, API
  details, limits and examples go in `docs/`.
- `Libraries` and `Pages` are tables with one row for each library or page and a one-sentence description.
- `Contributing` links to the repository's `CONTRIBUTING.md`. `License` names the license and says where the texts
  are.
- Link to a page of the same repository with a relative path, and to another repository with its full GitHub URL.
- A page tells how the product is now. Do not put plans, audits, status reports, session summaries, dates of work or
  TODO lists in a repository. Planned work is an issue in the `workspace` repository.
