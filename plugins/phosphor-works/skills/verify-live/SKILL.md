---
name: verify-live
description: "Verify Phosphor, Lambent, Facet, Mullion, Lanthorn, Lumen, Afterglow, or the full desktop environment in an isolated nested Phosphor session using workspace/tools/nested-phosphor. Covers headless and --visible runs, --de, --portal, --greeter, ctl, capture, dump, logs, stop --clean, and --demo-identity showcase rules. Use when: verify live, test in nested phosphor, test the full DE, test greeter, capture screenshot, check UI live, inspect compositor output."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Verify live in nested Phosphor

Use `workspace/tools/nested-phosphor` to verify visual, Wayland, IPC, plugin, and full desktop changes in a real
compositor. From a sibling repository, invoke `../workspace/tools/nested-phosphor`.

Every session runs in a private `HOME`, `XDG_RUNTIME_DIR`, private D-Bus session bus, and empty private system bus.
Processes cannot reach real monitor backlights or keyboard LEDs. Never send D-Bus calls to the user's running
desktop or restart the user's apps.

## Choose a session mode

| Goal | Start command |
| --- | --- |
| Headless compositor | `../workspace/tools/nested-phosphor start --session verify` |
| Full desktop environment | `../workspace/tools/nested-phosphor start --session verify --de` |
| Compositor with Lambent shell | `../workspace/tools/nested-phosphor start --session verify --shell` |
| Compositor with portal backend | `../workspace/tools/nested-phosphor start --session verify --shell --portal` |
| Greeter in kiosk mode | `../workspace/tools/nested-phosphor start --session verify --greeter` |
| Visible host window | `../workspace/tools/nested-phosphor start --session verify --de --visible` |

By default, `start` stages three directories inside `<session_dir>/runtime/`:

- `runtime/bin/` holds wrapper scripts for discovered suite tools (`phosphorctl`, `lambentctl`, `facet`, `mullion`,
  `afterglow`, `aglow`, `aglow-mux`, `lumen`, `lanthorn`) on `PATH`.
- `runtime/plugins/` holds user-owned `0755` copies of discovered `control/*.so` and `placement-engine/*.so` plugins
  exported via `PHOSPHOR_WORKS_PLUGIN_PATH` and `PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR`.
- `runtime/share/` holds staged shader packs, placement engine data, `phosphor.json`, suite `.desktop` entries, and
  portal configs prepended to `XDG_DATA_DIRS`.

Pass `--de` (or `--full-de`) to enable `--shell` and `--portal` together. If the host lacks `xdg-desktop-portal`,
`--de` prints a warning and starts Phosphor and Lambent without a portal. Explicit `--portal` exits with an error
when `xdg-desktop-portal` is missing.

Pass `--greeter` to run Phosphor with `--kiosk -- <lanthorn-bin>`. Do not combine `--greeter` with `--shell`, `--de`,
or `--portal`.

Pass `--set NAME` to prefer builds in `../.worktrees/NAME`, or `--build-dir DIR` to prefer a specific superbuild
directory. Inside a worktree checkout, the harness detects the change set automatically.

## Run a verification pass

1. Start an isolated session with a unique `--session` name:

   ```sh
   ../workspace/tools/nested-phosphor start --session verify --de --output 1280x720
   ```

2. Launch any suite app inside the session environment. Use `--app` on `start`, or use `run`:

   ```sh
   ../workspace/tools/nested-phosphor run --session verify --bg -- facet
   ../workspace/tools/nested-phosphor run --session verify --bg -- mullion
   ../workspace/tools/nested-phosphor run --session verify --bg -- afterglow
   ../workspace/tools/nested-phosphor run --session verify --bg -- afterglow -e lumen /path/to/clip.mp4
   ```

3. Drive the compositor, shell, or terminal through `ctl`:

   ```sh
   ../workspace/tools/nested-phosphor ctl --session verify phosphor call outputs.list
   ../workspace/tools/nested-phosphor ctl --session verify lambent list
   ../workspace/tools/nested-phosphor ctl --session verify afterglow ls
   ```

4. Inspect the live scene with `dump` and `capture`:

   ```sh
   ../workspace/tools/nested-phosphor dump --session verify
   ../workspace/tools/nested-phosphor capture --session verify <scratchpad>/verify.png
   ```

5. Read the captured PNG with the Read tool to confirm the visual result.

6. When something fails, check process health and logs:

   ```sh
   ../workspace/tools/nested-phosphor status --session verify --json
   ../workspace/tools/nested-phosphor logs --session verify compositor -n 80
   ../workspace/tools/nested-phosphor logs --session verify shell -n 80
   ../workspace/tools/nested-phosphor logs --session verify portal -n 80
   ../workspace/tools/nested-phosphor logs --session verify facet -n 80
   ```

7. When you finish, stop every managed process and delete the session directory:

   ```sh
   ../workspace/tools/nested-phosphor stop --session verify --clean
   ```

`stop` terminates only recorded PIDs whose `/proc` start time matches. Never use `pkill` or `killall`.

## Showcase media and demo identity

When you capture screenshots or videos for public docs or release notes, hide host account details:

1. Start the session with `--demo-identity NAME@HOST` and `--seed-home DIR`:

   ```sh
   ../workspace/tools/nested-phosphor start --session demo --de --output 1920x1080 \
       --demo-identity demo@studio --seed-home <scratchpad>/demo-home
   ```

2. Launch every demo app with `nested-phosphor run`.

3. Capture into a path outside the repository (such as `<scratchpad>/shot.png`).

4. Inspect every captured image for host usernames, hostnames, checkout paths, or personal data before publishing.

5. Clean up the demo session with `stop --session demo --clean`.

Do not source `env.sh` in a host shell, because host commands bypass the sandbox and reach host devices.

`--demo-identity` sets `USER`, `LOGNAME`, `HOSTNAME`, and `TZ=UTC` (override with `--tz`). When `bwrap` is
installed, session processes share one user and PID namespace, while each process gets its own mount and UTS
namespace. Each sandbox mounts the suite checkout read-only at `/opt/phosphor-works` and exposes only
`/home/<NAME>` under `/home`.
