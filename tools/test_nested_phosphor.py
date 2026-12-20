#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and lifecycle tests for workspace/tools/nested-phosphor."""

from __future__ import annotations

import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

TOOL_PATH = Path(__file__).resolve().parent / "nested-phosphor"


def load_tool():
    loader = importlib.machinery.SourceFileLoader("nested_phosphor", str(TOOL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"could not load module spec for {TOOL_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


np = load_tool()


def write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def write_elf(path: Path, needed: list[str], runpath: str) -> Path:
    """A minimal 64-bit ELF file with a dynamic section that lists needed and runpath. It does not run."""
    strings = b"\0"
    offsets = []
    for text in [*needed, runpath]:
        offsets.append(len(strings))
        strings += text.encode() + b"\0"
    dynamic_entries = [(1, off) for off in offsets[:-1]] + [(29, offsets[-1])]
    strtab = 64 + 2 * 56
    dyn = strtab + len(strings)
    dynamic_entries += [(5, strtab), (0, 0)]
    dyn_bytes = b"".join(struct.pack("<qQ", t, v) for t, v in dynamic_entries)
    size = dyn + len(dyn_bytes)
    header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 64, 0, 0, 64, 56, 2, 64, 0, 0)
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, size, size, 0x1000)
    dynamic = struct.pack("<IIQQQQQQ", 2, 6, dyn, dyn, dyn, len(dyn_bytes), len(dyn_bytes), 8)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + load + dynamic + strings + dyn_bytes)
    path.chmod(0o755)
    return path


class NestedPhosphorUnitTests(unittest.TestCase):
    def test_detect_repo_context_main_and_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main_script = root / "workspace" / "tools" / "nested-phosphor"
            main_script.parent.mkdir(parents=True)
            main_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            ctx = np.detect_repo_context(main_script, change_set="")
            self.assertEqual(ctx.workspace_dir, (root / "workspace").resolve())
            self.assertEqual(ctx.suite_root, root.resolve())
            self.assertIsNone(ctx.change_set)

            wt_script = root / ".worktrees" / "demo-set" / "workspace" / "tools" / "nested-phosphor"
            wt_script.parent.mkdir(parents=True)
            wt_script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            ctx_wt = np.detect_repo_context(wt_script)
            self.assertEqual(ctx_wt.suite_root, root.resolve())
            self.assertEqual(ctx_wt.change_set, "demo-set")

    def test_drop_home_dirs_lexical_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir()
            outside = root / "nix-store-profile"
            outside.mkdir()
            nix_link = fake_home / ".nix-profile"
            nix_link.symlink_to(outside)
            inside = fake_home / ".local" / "share"
            inside.mkdir(parents=True)
            system_dir = root / "usr" / "share"
            system_dir.mkdir(parents=True)

            raw = ":".join([str(inside), str(nix_link), str(system_dir)])
            cleaned = np.drop_home_dirs(raw, str(fake_home))
            self.assertEqual(cleaned, str(system_dir))

    def test_build_private_env_scrubs_host_variables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_dir = Path(tmp) / "session"
            host_env = {
                "PATH": "/usr/bin:/bin",
                "HOME": "/home/realuser",
                "XDG_RUNTIME_DIR": "/run/user/1000",
                "XDG_DATA_DIRS": "/home/realuser/.local/share:/usr/local/share:/usr/share",
                "XDG_CONFIG_DIRS": "/home/realuser/.config/kdedefaults:/etc/xdg",
                "WAYLAND_DISPLAY": "wayland-0",
                "DISPLAY": ":0",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
                "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/dbus/system_bus_socket",
                "AFTERGLOW_PANE_ID": "16",
                "AFTERGLOW_SOCKET": "/run/user/1000/afterglow.sock",
                "KITTY_LISTEN_ON": "unix:/tmp/kitty",
                "VSCODE_IPC_HOOK": "/tmp/vscode",
                "LAMBENT_SOCKET": "/run/user/1000/lambent.sock",
                "PHOSPHOR_SOCKET": "/run/user/1000/phosphor.sock",
                "PHOSPHOR_VULKAN_VALIDATION": "1",
                "PIPEWIRE_RUNTIME_DIR": "/run/user/1000",
                "QT_QPA_PLATFORM": "xcb",
                "QT_QPA_PLATFORMTHEME": "kde",
                "XDG_CURRENT_DESKTOP": "KDE",
                "XDG_SESSION_DESKTOP": "plasma",
                "DESKTOP_SESSION": "plasma",
                "KDE_FULL_SESSION": "true",
                "KDE_SESSION_VERSION": "6",
                "XDG_SESSION_ID": "3",
                "LANG": "en_US.UTF-8",
            }
            env = np.build_private_env(host_env, session_dir)
            self.assertEqual(env["HOME"], str(session_dir / "home"))
            self.assertEqual(env["XDG_RUNTIME_DIR"], str(session_dir / "runtime"))
            self.assertEqual(env["XDG_DATA_DIRS"], "/usr/local/share:/usr/share")
            self.assertEqual(env["XDG_CONFIG_DIRS"], "/etc/xdg")
            self.assertEqual(env["LANG"], "en_US.UTF-8")
            # An unset DBUS_SYSTEM_BUS_ADDRESS makes libdbus use the host's /run/dbus socket.
            self.assertEqual(env["DBUS_SYSTEM_BUS_ADDRESS"], np.no_system_bus_address(session_dir))
            private = np.build_private_env(host_env, session_dir, system_bus_address="unix:path=/s/bus")
            self.assertEqual(private["DBUS_SYSTEM_BUS_ADDRESS"], "unix:path=/s/bus")
            for forbidden in (
                "WAYLAND_DISPLAY",
                "DISPLAY",
                "DBUS_SESSION_BUS_ADDRESS",
                "AFTERGLOW_PANE_ID",
                "AFTERGLOW_SOCKET",
                "KITTY_LISTEN_ON",
                "VSCODE_IPC_HOOK",
                "LAMBENT_SOCKET",
                "PHOSPHOR_SOCKET",
                "PHOSPHOR_VULKAN_VALIDATION",
                "PIPEWIRE_RUNTIME_DIR",
                "QT_QPA_PLATFORM",
                "QT_QPA_PLATFORMTHEME",
                "XDG_CURRENT_DESKTOP",
                "XDG_SESSION_DESKTOP",
                "DESKTOP_SESSION",
                "KDE_FULL_SESSION",
                "KDE_SESSION_VERSION",
                "XDG_SESSION_ID",
            ):
                self.assertNotIn(forbidden, env, f"{forbidden} must be scrubbed")

            env_kept = np.build_private_env(host_env, session_dir, keep_system_bus=True, keep_pipewire=True)
            self.assertEqual(env_kept["DBUS_SYSTEM_BUS_ADDRESS"], "unix:path=/run/dbus/system_bus_socket")
            self.assertEqual(env_kept["PIPEWIRE_RUNTIME_DIR"], "/run/user/1000")

    def test_compositor_command_keeps_validation_apart_from_test_mode(self) -> None:
        default = np.build_compositor_command("/b/phosphor", "headless", ["1280x720"])
        self.assertEqual(
            default,
            [
                "/b/phosphor",
                "--backend=headless",
                "--print-socket",
                "--print-ipc-socket",
                "--test-mode",
                "--no-xwayland",
                "--output",
                "1280x720",
            ],
        )
        self.assertNotIn("--vulkan-validation", default)

        validated = np.build_compositor_command("/b/phosphor", "headless", [], vulkan_validation=True)
        self.assertIn("--test-mode", validated)
        self.assertIn("--vulkan-validation", validated)

        bare = np.build_compositor_command(
            "/b/phosphor", "wayland", [], test_mode=False, xwayland=True, vulkan_validation=True, extra_args=["--x"]
        )
        self.assertNotIn("--test-mode", bare)
        self.assertNotIn("--no-xwayland", bare)
        self.assertIn("--vulkan-validation", bare)
        self.assertEqual(bare[-1], "--x")

    def test_write_env_file_does_not_leak_host_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_dir = Path(tmp) / "session"
            session_dir.mkdir()
            state = {
                "session": "s1",
                "wayland_display": "wayland-7",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "dbus_address": "unix:path=/tmp/fake-bus",
                "keep_system_bus": False,
                "keep_pipewire": False,
                "qt_plugin_paths": [str(session_dir / "plugins")],
                "path_prepend": [str(session_dir / "bin")],
                "binaries": {"phosphorctl": "/opt/phosphorctl", "lambentctl": "/opt/lambentctl"},
            }
            host_env = {
                "HOME": "/home/realuser",
                "XDG_DATA_DIRS": "/home/realuser/.local/share:/usr/share",
                "XDG_CONFIG_DIRS": "/etc/xdg",
                "DUMMY_SECRET_TOKEN": "super-secret-value-123",
                "BASH_FUNC_foo%%": "() { echo hi; }",
                "PWD": "/some/host/pwd",
                "TERM": "xterm-256color",
            }
            env_file = np.write_env_file(session_dir, state, host_env)
            content = env_file.read_text(encoding="utf-8")
            self.assertNotIn("DUMMY_SECRET_TOKEN", content)
            self.assertNotIn("super-secret-value-123", content)
            self.assertNotIn("BASH_FUNC_", content)
            self.assertNotIn("export PWD=", content)
            self.assertNotIn("export TERM=", content)
            self.assertIn("export WAYLAND_DISPLAY=wayland-7", content)
            self.assertIn("export QT_QPA_PLATFORM=wayland", content)
            self.assertIn("XDG_CURRENT_DESKTOP", content)
            self.assertIn("KDE_FULL_SESSION", content)
            self.assertIn("QT_QPA_PLATFORMTHEME", content)
            self.assertIn("export PHOSPHORCTL_BIN=/opt/phosphorctl", content)
            self.assertIn("export LAMBENTCTL_BIN=/opt/lambentctl", content)

    def test_proc_stat_rejects_zombie_and_dead_states(self) -> None:
        running = "1234 (phosphor) S 1 1234 1234 0 -1 4194304 10 0 0 0 0 0 0 0 20 0 1 0 987654 0 0"
        self.assertEqual(np.parse_proc_stat(running), 987654)
        for dead_state in ("Z", "X", "x"):
            stat_line = f"1234 (phosphor) {dead_state} 1 1234 1234 0 -1 4194304 10 0 0 0 0 0 0 0 20 0 1 0 987654 0 0"
            self.assertIsNone(np.parse_proc_stat(stat_line), f"state {dead_state} must be rejected")

    def test_process_matches_and_stop_reject_non_int_and_bool_pids(self) -> None:
        for bad_pid in (True, False, None, "123", 0, -5, 1.5):
            self.assertFalse(np.process_matches(bad_pid, 1))
            self.assertFalse(np.stop_recorded_process({"pid": bad_pid, "pid_start": 1}))
        self.assertFalse(np.process_matches(os.getpid(), True))
        self.assertFalse(np.process_matches(os.getpid(), "not-an-int"))

    def test_cmd_logs_rejects_path_traversal_and_non_positive_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session_dir = root / "sessions" / "s1"
            session_dir.mkdir(parents=True)
            (session_dir / "compositor.stderr").write_text("line1\nline2\n", encoding="utf-8")
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)

            for bad_name in ("../etc/passwd", "foo/bar", "..", "a/b"):
                args = argparse.Namespace(session="s1", dir=str(session_dir), name=bad_name, lines=10)
                with self.assertRaises(np.HarnessError, msg=f"expected refusal for log name {bad_name!r}"):
                    np.cmd_logs(args, ctx)

            for bad_lines in (0, -1, -100):
                args = argparse.Namespace(session="s1", dir=str(session_dir), name="compositor", lines=bad_lines)
                with self.assertRaises(np.HarnessError, msg=f"expected refusal for lines={bad_lines}"):
                    np.cmd_logs(args, ctx)

            self.assertEqual(np._tail_file(session_dir / "compositor.stderr", 0), "")
            self.assertEqual(np._tail_file(session_dir / "compositor.stderr", -3), "")

    def test_resolve_session_dir_refuses_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)
            host_env = {"HOME": str(root / "home"), "XDG_RUNTIME_DIR": str(root / "run")}
            for bad in ("relative/path", "/tmp", str(root / "home"), str(root), "/tmp/bad name"):
                with self.assertRaises(np.HarnessError, msg=f"expected refusal for {bad}"):
                    np.resolve_session_dir("default", bad, host_env, ctx)
            with self.assertRaises(np.HarnessError):
                np.resolve_session_dir("../escape", None, host_env, ctx)

    def test_resolve_suite_binary_prefers_worktree_over_main(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wt_build = root / ".worktrees" / "s1" / "Lambent" / "build" / "bin"
            wt_bin = write_executable(wt_build / "lambent", "#!/bin/sh\n")
            write_executable(wt_build / "lambentctl", "#!/bin/sh\n")
            main_bin = write_executable(root / "Lambent" / "build" / "bin" / "lambent", "#!/bin/sh\n")
            write_executable(root / "Lambent" / "build" / "bin" / "lambentctl", "#!/bin/sh\n")
            os.utime(main_bin, (wt_bin.stat().st_mtime + 100, wt_bin.stat().st_mtime + 100))
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set="s1")
            # The change set's build wins although the main checkout's build is newer.
            self.assertEqual(np.resolve_suite_binary("lambent", ctx), wt_bin.resolve())

    def test_choose_suite_binary_takes_the_newest_valid_build(self) -> None:
        """The media capture got a stale Lambent/build (no lambentctl) before a newer workspace/build-lambent."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stale = write_executable(root / "Lambent" / "build" / "bin" / "lambent", "#!/bin/sh\n")
            old = write_executable(root / "workspace" / "build" / "bin" / "lambent", "#!/bin/sh\n")
            write_executable(root / "workspace" / "build" / "bin" / "lambentctl", "#!/bin/sh\n")
            new = write_executable(root / "workspace" / "build-lambent" / "bin" / "lambent", "#!/bin/sh\n")
            new_ctl = write_executable(root / "workspace" / "build-lambent" / "bin" / "lambentctl", "#!/bin/sh\n")
            now = new.stat().st_mtime
            os.utime(old, (now - 1000, now - 1000))
            os.utime(stale, (now + 1000, now + 1000))  # newest, but it has no lambentctl
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)

            choice = np.choose_suite_binary("lambent", ctx)
            self.assertEqual(choice.path, new.resolve())
            self.assertIn("newest of 2", choice.reason)
            ctl = np.companion_binary("lambentctl", choice, ctx)
            self.assertEqual(ctl.path, new_ctl.resolve())
            self.assertEqual(ctl.reason, "beside lambent")

            # A named build directory without lambentctl is an error that names the skipped binary.
            with self.assertRaises(np.HarnessError) as err:
                np.choose_suite_binary("lambent", ctx, explicit_build=str(root / "Lambent" / "build"))
            self.assertIn("no lambentctl beside it", str(err.exception))
            # --build-dir comes before the newest build.
            choice = np.choose_suite_binary("lambent", ctx, superbuild_dir=str(root / "workspace" / "build"))
            self.assertEqual(choice.path, old.resolve())

            # Only builds without the control tool: the error lists them.
            (root / "workspace" / "build" / "bin" / "lambentctl").unlink()
            new_ctl.unlink()
            with mock.patch.object(np.shutil, "which", return_value=None):
                with self.assertRaises(np.HarnessError) as err:
                    np.choose_suite_binary("lambent", ctx)
            self.assertIn(str(stale), str(err.exception))

    def test_choose_suite_binary_covers_the_other_apps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)
            # Afterglow builds afterglow/afterglow and afterglow/aglow.
            ag_old = write_executable(root / "Afterglow" / "build" / "afterglow" / "afterglow", "#!/bin/sh\n")
            write_executable(root / "Afterglow" / "build" / "afterglow" / "aglow", "#!/bin/sh\n")
            ag_new = write_executable(root / "Afterglow" / "build-release" / "afterglow" / "afterglow", "#!/bin/sh\n")
            write_executable(root / "Afterglow" / "build-release" / "afterglow" / "aglow", "#!/bin/sh\n")
            os.utime(ag_old, (ag_new.stat().st_mtime - 100, ag_new.stat().st_mtime - 100))
            self.assertEqual(np.choose_suite_binary("afterglow", ctx).path, ag_new.resolve())
            # Phosphor in a single-app superbuild, with phosphorctl beside it.
            ph = write_executable(root / "workspace" / "build-phosphor" / "Phosphor" / "phosphor", "#!/bin/sh\n")
            ph_ctl = write_executable(root / "workspace" / "build-phosphor" / "Phosphor" / "phosphorctl", "#!/bin/sh\n")
            choice = np.choose_suite_binary("phosphor", ctx)
            self.assertEqual(choice.path, ph.resolve())
            self.assertEqual(np.companion_binary("phosphorctl", choice, ctx).path, ph_ctl.resolve())
            # Lumen needs no control tool.
            lumen = write_executable(root / "Lumen" / "build-release" / "bin" / "lumen", "#!/bin/sh\n")
            self.assertEqual(np.choose_suite_binary("lumen", ctx).path, lumen.resolve())
            # The run command resolves a bare suite app name by the same rule.
            with contextlib.redirect_stderr(io.StringIO()) as err:
                cmd = np._resolve_suite_command(["afterglow", "-e", "sh"], ctx, None)
            self.assertEqual(cmd[0], str(ag_new.resolve()))
            self.assertIn(f"afterglow: {ag_new.resolve()} (newest of 2", err.getvalue())

    def test_seed_shell_keeps_settings_and_follows_the_build(self) -> None:
        """--seed-shell replaced only the shell files, and took them from the chosen Lambent build's tree."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for tree, marker in ((root / "Lambent", "main"), (root / ".worktrees" / "s1" / "Lambent", "worktree")):
                shell = tree / "lambent" / "shell"
                (shell / "shaders").mkdir(parents=True)
                (shell / "shell.qml").write_text(f"// {marker}\n", encoding="utf-8")
                (shell / "shaders" / "glow.frag").write_text("void main() {}\n", encoding="utf-8")
            build = root / ".worktrees" / "s1" / "Lambent" / "build"
            lambent = write_executable(build / "bin" / "lambent", "#!/bin/sh\n")
            (build / "CMakeCache.txt").write_text(
                f"CMAKE_HOME_DIRECTORY:INTERNAL={root / '.worktrees' / 's1' / 'Lambent'}\n"
                f"Lambent_SOURCE_DIR:STATIC={root / '.worktrees' / 's1' / 'Lambent'}\n",
                encoding="utf-8",
            )
            # No --set: the context has no change set, but the chosen build is in the worktree.
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)
            source, origin = np.resolve_lambent_shell_tree(ctx, lambent)
            self.assertEqual(source, root / ".worktrees" / "s1" / "Lambent" / "lambent" / "shell")
            self.assertIn("source tree of", origin)
            self.assertEqual(np.resolve_lambent_shell_tree(ctx)[0], root / "Lambent" / "lambent" / "shell")

            dest = root / "home" / "config" / "phosphor-works" / "lambent"
            dest.mkdir(parents=True)
            (dest / "appearance.json").write_text('{"accent": "#3daee9"}', encoding="utf-8")
            (dest / "shell.qml").write_text("// old\n", encoding="utf-8")
            np.seed_shell_tree(source, dest)
            self.assertEqual((dest / "shell.qml").read_text(), "// worktree\n")
            self.assertEqual((dest / "appearance.json").read_text(), '{"accent": "#3daee9"}')
            self.assertTrue((dest / "shaders" / "glow.frag").is_file())
            # A file of the last seed that the tree dropped goes; the settings stay.
            (source / "shaders" / "glow.frag").unlink()
            np.seed_shell_tree(source, dest)
            self.assertFalse((dest / "shaders" / "glow.frag").exists())
            self.assertFalse((dest / "shaders").exists())  # the folder that this left empty goes too
            self.assertTrue((dest / "appearance.json").is_file())
            # A file that became a folder, and a folder that became a file.
            (source / "shaders").rmdir()
            (source / "shaders").write_text("now a file\n", encoding="utf-8")
            (source / "panel").mkdir()
            (source / "panel" / "Panel.qml").write_text("// panel\n", encoding="utf-8")
            np.seed_shell_tree(source, dest)
            (source / "panel" / "Panel.qml").unlink()
            (source / "panel").rmdir()
            (source / "panel").write_text("now a file\n", encoding="utf-8")
            (source / "shaders").unlink()
            (source / "shaders").mkdir()
            (source / "shaders" / "glow.frag").write_text("// back\n", encoding="utf-8")
            np.seed_shell_tree(source, dest)
            self.assertEqual((dest / "panel").read_text(), "now a file\n")
            self.assertEqual((dest / "shaders" / "glow.frag").read_text(), "// back\n")
            # A folder that an older harness seeded has no manifest: its shell files go, its settings stay.
            old = root / "old-seed"
            (old / "gone").mkdir(parents=True)
            (old / "gone" / "Old.qml").write_text("// old\n", encoding="utf-8")
            (old / "gone" / "qmldir").write_text("module gone\n", encoding="utf-8")
            (old / "appearance.json").write_text("{}", encoding="utf-8")
            (old / "wallpaper.png").write_bytes(b"PNG")  # an image of the seeded HOME, not shell code
            np.seed_shell_tree(source, old)
            self.assertFalse((old / "gone").exists())
            self.assertTrue((old / "appearance.json").is_file())
            self.assertTrue((old / "wallpaper.png").is_file())
            self.assertTrue((old / "shell.qml").is_file())

    def test_identity_keeps_suite_paths_that_the_sandbox_moves(self) -> None:
        """A sanitizer suppressions file or PATH entry in the suite checkout shows at /opt/phosphor-works in the
        sandbox, so the identity filter keeps it. Other paths that name the account go."""
        host_env = {
            "USER": "someone", "LOGNAME": "someone", "HOME": "/home/someone",
            "PATH": "/home/someone/pw/workspace/build/bin:/home/someone/.local/bin:/usr/bin",
            "ASAN_OPTIONS": "suppressions=/home/someone/pw/workspace/asan.supp",
            "LSAN_OPTIONS": "suppressions=/home/someone/leaks.supp",
        }
        identity = {"user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": "/home/someone/pw"}
        env = np.build_private_env(host_env, Path("/run/user/1000/s"), identity=identity)
        self.assertEqual(env["ASAN_OPTIONS"], "suppressions=/home/someone/pw/workspace/asan.supp")
        self.assertNotIn("LSAN_OPTIONS", env)
        self.assertEqual(env["PATH"], "/home/someone/pw/workspace/build/bin:/usr/bin")
        # Without bubblewrap nothing moves, so the suite path names the account and goes too.
        env = np.build_private_env(host_env, Path("/run/user/1000/s"), identity={**identity, "bwrap": ""})
        self.assertNotIn("ASAN_OPTIONS", env)

    def test_library_dirs_follow_the_loader_order(self) -> None:
        """A library is looked up in LD_LIBRARY_PATH (the folders found so far) before the RUNPATH of the object
        that needs it, so only the copy that the loader takes adds its RUNPATH."""
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp).resolve()
            a, b, c, d = (suite / "build" / name for name in "abcd")
            binary = write_elf(suite / "build" / "bin" / "app", ["libX.so"], str(a))
            write_elf(a / "libX.so", ["libY.so"], str(b))
            write_elf(a / "libY.so", [], str(c))  # found first: LD_LIBRARY_PATH holds a
            write_elf(b / "libY.so", [], str(d))  # the RUNPATH copy, which the loader never takes
            for folder in (c, d):
                folder.mkdir()
            self.assertEqual(np.library_dirs(binary, suite), [a, b, c])

    def test_elf_dynamic_reads_a_real_binary(self) -> None:
        sh = Path("/bin/sh").resolve()
        needed, _dirs = np.elf_dynamic(sh)
        if not needed:
            self.skipTest("/bin/sh is not a dynamic ELF file here")
        self.assertTrue(any(n.startswith("libc.so") for n in needed), needed)
        self.assertEqual(np.elf_dynamic(Path(__file__)), ([], []))

    def test_plugin_paths_come_from_the_chosen_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chosen = write_executable(root / "workspace" / "build-lambent" / "bin" / "lambent", "#!/bin/sh\n")
            (root / "workspace" / "build-lambent" / "plugins").mkdir()
            (root / "workspace" / "build" / "plugins").mkdir(parents=True)  # an older superbuild
            (root / "workspace" / "build-x" / "Lambent" / "plugins").mkdir(parents=True)
            self.assertEqual(np.resolve_plugin_paths(chosen), [str((root / "workspace" / "build-lambent" / "plugins").resolve())])
            self.assertEqual(
                np.resolve_plugin_paths(None, str(root / "workspace" / "build-x")),
                [str((root / "workspace" / "build-x" / "Lambent" / "plugins").resolve())],
            )
            self.assertEqual(np.resolve_plugin_paths(None), [])

    def test_path_is_the_last_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set="s1")
            with mock.patch.object(np.shutil, "which", return_value="/usr/bin/lumen"):
                choice = np.choose_suite_binary("lumen", ctx)
            self.assertEqual((choice.path, choice.reason), (Path("/usr/bin/lumen"), "PATH"))
            with mock.patch.object(np.shutil, "which", return_value=None):
                self.assertIsNone(np.choose_suite_binary("lumen", ctx))

    def test_bare_control_tools_come_from_the_session_or_their_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)
            session_ctl = write_executable(root / "session-build" / "phosphorctl", "#!/bin/sh\n")
            write_executable(root / "workspace" / "build-new" / "bin" / "phosphorctl", "#!/bin/sh\n")  # newer
            old_ag = write_executable(root / "Afterglow" / "build" / "afterglow" / "afterglow", "#!/bin/sh\n")
            write_executable(root / "Afterglow" / "build" / "afterglow" / "aglow", "#!/bin/sh\n")
            new_ag = write_executable(root / "Afterglow" / "build-release" / "afterglow" / "afterglow", "#!/bin/sh\n")
            new_aglow = write_executable(root / "Afterglow" / "build-release" / "afterglow" / "aglow", "#!/bin/sh\n")
            os.utime(old_ag, (new_ag.stat().st_mtime - 100, new_ag.stat().st_mtime - 100))
            with contextlib.redirect_stderr(io.StringIO()) as err:
                cmd = np._resolve_suite_command(["phosphorctl", "call", "x"], ctx, None, {"phosphorctl": str(session_ctl)})
                aglow = np._resolve_suite_command(["aglow", "run"], ctx, None, {})
            self.assertEqual(cmd, [str(session_ctl), "call", "x"])
            self.assertIn("the binary of this session", err.getvalue())
            self.assertEqual(aglow, [str(new_aglow.resolve()), "run"])
            self.assertIn("beside afterglow", err.getvalue())

    def test_record_alive_follows_a_group_after_its_leader(self) -> None:
        proc = subprocess.Popen(["sh", "-c", "sleep 30 & exit 0"], start_new_session=True)
        entry = np.record_process(proc, name="g", cmd=["sh"], group=True)
        proc.wait(timeout=10)
        try:
            self.assertFalse(np.process_matches(entry["pid"], entry["pid_start"]))
            self.assertTrue(np.group_pids(entry["pid"]))
            self.assertTrue(np.record_alive(entry))
            self.assertFalse(np.record_alive({**entry, "group": False}))
            self.assertTrue(np.stop_recorded_process(entry))
            self.assertFalse(np.record_alive(entry))
            self.assertEqual(np.group_pids(entry["pid"]), [])
        finally:
            for pid in np.group_pids(entry["pid"]):
                os.kill(pid, 9)

    def test_usable_bwrap_probes_namespaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failing = write_executable(Path(tmp) / "bwrap", "#!/bin/sh\necho 'no user namespaces' >&2\nexit 1\n")
            with mock.patch.object(np.shutil, "which", return_value=str(failing)):
                self.assertEqual(np.usable_bwrap(), "")
            with mock.patch.object(np.shutil, "which", return_value=None):
                self.assertEqual(np.usable_bwrap(), "")
            working = write_executable(Path(tmp) / "bwrap-ok", "#!/bin/sh\nexit 0\n")
            with mock.patch.object(np.shutil, "which", return_value=str(working)):
                self.assertEqual(np.usable_bwrap(), str(working))

    def test_status_of_a_first_version_session_says_host_bus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_dir = Path(tmp) / "sessions" / "old"
            session_dir.mkdir(parents=True)
            state = {"version": 1, "session": "old", "session_dir": str(session_dir), "keep_system_bus": False,
                     "processes": {"compositor": None, "dbus": None, "shell": None, "apps": []}}
            (session_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            ctx = np.RepoContext(workspace_dir=Path(tmp) / "workspace", suite_root=Path(tmp), change_set=None)
            args = argparse.Namespace(session="old", dir=str(session_dir), json=True)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                np.cmd_status(args, ctx)
            self.assertEqual(json.loads(out.getvalue())["system_bus"], "host")

    def test_seed_and_keep_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session_dir = root / "session"
            (session_dir / "home" / "config").mkdir(parents=True)
            (session_dir / "home" / "config" / "old.json").write_text("{}", encoding="utf-8")
            (session_dir / "runtime").mkdir()
            (session_dir / "state.json").write_text("{}", encoding="utf-8")
            np._reset_session_dir(session_dir, keep_home=True)
            self.assertTrue((session_dir / "home" / "config" / "old.json").is_file())
            self.assertFalse((session_dir / "runtime").exists())
            self.assertFalse((session_dir / "state.json").exists())
            np._reset_session_dir(session_dir, keep_home=False)
            self.assertFalse((session_dir / "home").exists())

            seed = root / "seed"
            (seed / "config" / "phosphor-works").mkdir(parents=True)
            (seed / "config" / "phosphor-works" / "a.json").write_text('{"a": 1}', encoding="utf-8")
            (seed / ".bashrc").write_text("PS1='$ '\n", encoding="utf-8")
            np.check_seed(seed, session_dir)
            np.seed_home(session_dir / "home", seed)
            self.assertEqual((session_dir / "home" / "config" / "phosphor-works" / "a.json").read_text(), '{"a": 1}')
            self.assertTrue((session_dir / "home" / ".bashrc").is_file())
            with self.assertRaises(np.HarnessError):
                np.check_seed(root, session_dir)  # the seed holds the session itself
            with self.assertRaises(np.HarnessError):
                np.check_seed(root / "missing", session_dir)
            with self.assertRaises(np.HarnessError):
                np.check_seed(session_dir / "home", session_dir)  # start resets what is in the session
            (seed / "link-in").symlink_to(".bashrc")
            np.check_seed(seed, session_dir)  # a relative link inside the seed is fine
            (seed / "abs-link").symlink_to(seed / ".bashrc")
            with self.assertRaises(np.HarnessError):
                np.check_seed(seed, session_dir)  # an absolute link shows the host path in the private HOME
            (seed / "abs-link").unlink()
            (seed / "config" / "link-out").symlink_to(root)
            with self.assertRaises(np.HarnessError):
                np.check_seed(seed, session_dir)

    def test_demo_identity_environment_and_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session_dir = root / "session"
            host_env = {
                "PATH": "/home/realuser/.local/bin:/usr/bin",
                "HOME": "/home/realuser",
                "USER": "realuser",
                "LOGNAME": "realuser",
                "MAIL": "/var/spool/mail/realuser",
                "OLDPWD": "/home/realuser/Projects",
                "LANG": "C.UTF-8",
                "LC_TIME": "C.UTF-8",
                "EMAIL": "real.person@example.org",
                "GIT_AUTHOR_NAME": "Real Person",
                "GIT_COMMITTER_EMAIL": "real.person@example.org",
                "DEBFULLNAME": "Real Person",
                "NAME": "Real Person",
                "SOME_TOOL_TOKEN": "x",
            }
            with mock.patch.object(np.socket, "gethostname", return_value="realhost"):
                env = np.build_private_env(
                    host_env, session_dir, identity={"user": "demo", "host": "phosphor", "bwrap": ""}, tz="UTC"
                )
                wrapped_env = np.build_private_env(
                    host_env, session_dir, identity={"user": "demo", "host": "phosphor", "bwrap": "/usr/bin/bwrap"}
                )
            self.assertEqual((env["USER"], env["LOGNAME"], env["HOSTNAME"], env["TZ"]), ("demo", "demo", "phosphor", "UTC"))
            self.assertEqual(env["PATH"], "/usr/bin")
            self.assertNotIn("MAIL", env)
            self.assertNotIn("OLDPWD", env)
            self.assertEqual((env["LANG"], env["LC_TIME"]), ("C.UTF-8", "C.UTF-8"))
            self.assertFalse([v for v in env.values() if "Real Person" in v or "real.person" in v])
            for gone in ("EMAIL", "GIT_AUTHOR_NAME", "GIT_COMMITTER_EMAIL", "DEBFULLNAME", "NAME", "SOME_TOOL_TOKEN"):
                self.assertNotIn(gone, env)
            self.assertEqual(env["HOME"], str(session_dir / "home"))

            # env.sh applies the identity too, and unsets what the identity keeps out.
            env_state = {
                "session": "s", "wayland_display": "wayland-1", "phosphor_socket": "/p", "lambent_socket": "/l",
                "dbus_address": "unix:path=/b", "identity": {"user": "demo", "host": "stage", "bwrap": ""}, "tz": "UTC",
            }
            session_dir.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(np.socket, "gethostname", return_value="realhost"):
                text = np.write_env_file(session_dir, env_state, host_env).read_text()
            self.assertIn("export USER=demo", text)
            self.assertIn("export LOGNAME=demo", text)
            self.assertIn("export HOSTNAME=stage", text)
            self.assertIn("export TZ=UTC", text)
            unset_line = next(ln for ln in text.splitlines() if ln.startswith("unset "))
            for gone in ("EMAIL", "GIT_AUTHOR_NAME", "DEBFULLNAME", "NAME", "MAIL"):
                self.assertIn(f" {gone}", unset_line)
            self.assertNotIn("Real Person", text)
            self.assertEqual(wrapped_env["HOME"], "/home/demo")
            self.assertEqual(wrapped_env["XDG_CONFIG_HOME"], "/home/demo/config")
            self.assertFalse(any("realuser" in v or "realhost" in v for v in wrapped_env.values()))

            for bad in ("demo", "Demo@x", "demo@", "demo@-x", "de mo@x"):
                with self.assertRaises(np.HarnessError, msg=bad):
                    np.parse_identity(bad)
            self.assertEqual(np.parse_identity("demo@phosphor"), ("demo", "phosphor"))

            etc = root / "etc"
            etc.mkdir()
            uid, gid = os.getuid(), os.getgid()
            (etc / "passwd").write_text(
                f"root:x:0:0::/root:/bin/sh\nrealuser:x:{uid}:{gid}:Real Name:/home/realuser:/bin/zsh\n"
                "other:x:1500:1500::/home/other:/bin/sh\nnobody:x:65534:65534::/:/bin/false\n",
                encoding="utf-8",
            )
            (etc / "group").write_text(f"root:x:0:\nwheel:x:998:realuser,admin\nrealuser:x:{gid}:\n", encoding="utf-8")
            with mock.patch.object(np.pwd, "getpwuid", return_value=mock.Mock(pw_name="realuser")):
                ident = np.write_identity_files(session_dir, "demo", "phosphor", etc=etc)
            passwd = (ident / "passwd").read_text()
            group = (ident / "group").read_text()
            self.assertNotIn("realuser", passwd + group)
            self.assertNotIn("other", passwd)
            self.assertIn(f"demo:x:{uid}:{gid}:demo:/home/demo:/bin/bash", passwd)
            self.assertIn("nobody:x:65534", passwd)
            self.assertIn("wheel:x:998:admin", group)
            self.assertEqual((ident / "hostname").read_text(), "phosphor\n")
            for system in ("root", "nobody", "wheel"):
                with self.assertRaises(np.HarnessError, msg=system):
                    np.write_identity_files(session_dir, system, "phosphor", etc=etc)

            self.assertEqual(np.wrap_identity({"session_dir": str(session_dir)}, ["x"]), ["x"])

    def test_demo_identity_sandbox_hides_the_account(self) -> None:
        """No path of the sandboxed command or environment names the account (a made-up name: someone)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            suite = root / "home" / "someone" / "pw"
            build = suite / "workspace" / "build-lambent"
            libs = build / "_deps" / "phosphor-libs-build" / "libs"
            # The binary's RUNPATH gives ipc, then bin. libPhosphorIpc needs libDeep from its own RUNPATH. A test
            # variant of a library (grown-layout) sits in the tree, in no RUNPATH, and must stay out.
            lambent = write_elf(build / "bin" / "lambent", ["libPhosphorIpc.so", "libc.so.6"],
                                f"{libs.resolve()}/ipc:{build.resolve()}/bin:/usr/lib")
            write_elf(libs / "ipc" / "libPhosphorIpc.so", ["libDeep.so"], "$ORIGIN/../deep")
            write_elf(libs / "deep" / "libDeep.so", [], "")
            write_elf(libs / "wayland" / "grown-layout" / "libPhosphorWayland.so", [], "")
            # A build outside the suite, below /tmp (tempfile's folder), is bound at its own path.
            outside = root / "scratch-build" / "lib"
            write_elf(suite / "Afterglow" / "build" / "afterglow" / "afterglow", ["libAg.so", "libOut.so"],
                      f"{suite.resolve()}/Afterglow/build/libs:{outside.resolve()}")
            write_elf(suite / "Afterglow" / "build" / "libs" / "libAg.so", [], "")
            write_elf(outside / "libOut.so", [], "")
            expected = [libs.resolve() / "ipc", build.resolve() / "bin", libs.resolve() / "deep"]
            self.assertEqual(np.library_dirs(lambent.resolve(), suite.resolve()), expected)
            self.assertEqual(np.library_dirs(build / "bin" / "missing", suite.resolve()), [])
            session_dir = root / "run" / "session"
            state = {
                "session_dir": str(session_dir),
                "identity": {
                    "user": "demo",
                    "host": "stage",
                    "bwrap": "/usr/bin/bwrap",
                    "suite_root": str(suite.resolve()),
                    "account_words": ["someone", str(root / "home" / "someone")],
                },
                "binaries": {"afterglow": str(suite / "Afterglow" / "build" / "afterglow" / "afterglow")},
            }
            env = {
                "PATH": f"{build.resolve()}/bin:{root}/home/someone/.local/bin:/usr/bin",
                "QT_PLUGIN_PATH": f"{build.resolve()}/plugins",
                "HOME": "/home/demo",
                "MAIL": "/var/spool/mail/someone",
                "LD_LIBRARY_PATH": "/usr/lib/extra",
                # A session variable stays even if its path named the account, which start refuses up front.
                "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/run/someone/bus",
            }
            cmd, out = np.prepare_launch(state, [str(lambent), "--flag", f"{suite.resolve()}/data"], env)
            text = " ".join(cmd) + " " + " ".join(f"{k}={v}" for k, v in out.items())
            self.assertEqual(cmd[0], "/usr/bin/bwrap")
            pairs = list(zip(cmd, cmd[1:]))
            for private in ("/home", "/opt", "/media", "/mnt", "/run/media", "/run/dbus"):
                self.assertIn(("--tmpfs", private), pairs)
            # Every process of the session shares one /tmp, a folder of the session.
            self.assertEqual(cmd[cmd.index("/tmp") - 2 : cmd.index("/tmp")], ["--bind", str(session_dir / "tmp")])
            self.assertNotIn("/media", [cmd[k + 1] for k, a in enumerate(cmd) if a == "--bind"])
            self.assertNotIn("/run/user", cmd[: cmd.index("--")])  # host mounts below it stay out
            self.assertIn(("--dev-bind", "/dev"), pairs)
            # The session directory is writable even inside the read-only suite checkout: its bind comes later.
            self.assertGreater(cmd.index(str(session_dir)), cmd.index(str(suite.resolve())))
            self.assertEqual(cmd[cmd.index(str(session_dir)) - 1], "--bind")
            self.assertEqual(cmd[-3:], ["/opt/phosphor-works/workspace/build-lambent/bin/lambent", "--flag",
                                        "/opt/phosphor-works/data"])
            ro = cmd.index("--ro-bind")
            self.assertEqual(cmd[ro + 1 : ro + 3], [str(suite.resolve()), "/opt/phosphor-works"])
            self.assertIn("--unshare-uts", cmd)
            self.assertEqual(cmd[cmd.index("--hostname") + 1], "stage")
            self.assertEqual(cmd[cmd.index("/home/demo") - 1], str(session_dir / "home"))
            self.assertEqual(out["PATH"], "/opt/phosphor-works/workspace/build-lambent/bin:/usr/bin")
            self.assertEqual(out["QT_PLUGIN_PATH"], "/opt/phosphor-works/workspace/build-lambent/plugins")
            # The program's libraries come first, then those of the session's other binaries.
            self.assertEqual(
                out["LD_LIBRARY_PATH"],
                "/opt/phosphor-works/workspace/build-lambent/_deps/phosphor-libs-build/libs/ipc:"
                "/opt/phosphor-works/workspace/build-lambent/bin:"
                "/opt/phosphor-works/workspace/build-lambent/_deps/phosphor-libs-build/libs/deep:"
                f"/opt/phosphor-works/Afterglow/build/libs:{outside.resolve()}:/usr/lib/extra",
            )
            self.assertEqual(cmd[cmd.index(str(outside.resolve())) - 1], "--bind")
            self.assertNotIn("MAIL", out)
            self.assertEqual(out["DBUS_SYSTEM_BUS_ADDRESS"], "unix:path=/run/someone/bus")
            del out["DBUS_SYSTEM_BUS_ADDRESS"]
            # Outside the bwrap arguments (which bind the real checkout), nothing names the account.
            self.assertNotIn("someone", " ".join(cmd[cmd.index("--") :]) + " ".join(out.values()))
            self.assertEqual(text.count("someone"), 2)  # the source of the read-only bind, and the bus above
            # A host folder whose name holds the account (a runner's /opt/runner-cache) stays out.
            opt = root / "opt"
            for entry in ("someone-cache", "tools"):
                (opt / entry).mkdir(parents=True)
            self.assertEqual(np._bind_entries(str(opt), (), ("someone",)), ["--bind", str(opt / "tools"), str(opt / "tools")])
            # With the host system bus, the sandbox shows the host's /run/dbus.
            host_cmd, _ = np.prepare_launch({**state, "system_bus": "host"}, [str(lambent)], {})
            self.assertNotIn(("--tmpfs", "/run/dbus"), list(zip(host_cmd, host_cmd[1:])))
            with self.assertRaises(np.HarnessError):
                np.wrap_identity(state, [str(root / "home" / "someone" / "tool")])  # in /home, outside the suite
            # The sandbox starts in the caller's folder when it shows that folder, else in the private HOME.
            self.assertEqual(np.sandbox_cwd(f"{suite.resolve()}/workspace", state, "/home/demo"), "/opt/phosphor-works/workspace")
            self.assertEqual(np.sandbox_cwd("/usr/share", state, "/home/demo"), "/usr/share")
            self.assertEqual(np.sandbox_cwd(str(session_dir), state, "/home/demo"), str(session_dir))
            for hidden in ("/home/other", "/tmp/x", "/run/user/1000", str(root / "home" / "someone" / "x")):
                self.assertEqual(np.sandbox_cwd(hidden, state, "/home/demo"), "/home/demo", hidden)

    def test_demo_identity_without_bubblewrap_warns(self) -> None:
        ctx = np.RepoContext(workspace_dir=Path("/w/workspace"), suite_root=Path("/w"), change_set=None)
        args = argparse.Namespace(demo_identity="demo@stage", tz=None)
        with mock.patch.object(np.shutil, "which", return_value=None), contextlib.redirect_stderr(io.StringIO()) as err:
            identity, tz = np._identity_options(args, ctx)
        self.assertEqual((identity["user"], identity["host"], identity["bwrap"], tz), ("demo", "stage", "", "UTC"))
        self.assertIn("bwrap (bubblewrap) is not installed", err.getvalue())
        self.assertEqual(np.wrap_identity({"session_dir": "/s", "identity": identity}, ["x"]), ["x"])
        args = argparse.Namespace(demo_identity=None, tz="Europe/Berlin")
        self.assertEqual(np._identity_options(args, ctx), (None, "Europe/Berlin"))
        with self.assertRaises(np.HarnessError):
            np._identity_options(argparse.Namespace(demo_identity=None, tz="UTC; rm -rf /"), ctx)


def write_mocks(bins: Path) -> dict[str, Path]:
    """Mock phosphor, phosphorctl, lambent, lambentctl and an app that record their environment in the runtime
    directory. The mock phosphor also records the seeded file config/seed.txt as it finds it at start."""
    mock_phosphor = write_executable(
        bins / "phosphor",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, signal, socket, sys, time
            from pathlib import Path

            runtime = Path(os.environ["XDG_RUNTIME_DIR"])
            wl_name = "wayland-99"
            wl_path = runtime / wl_name
            ipc_path = Path(os.environ["PHOSPHOR_SOCKET"])

            Path(runtime / "phosphor.env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
            Path(runtime / "phosphor.args.json").write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
            seeded = Path(os.environ["XDG_CONFIG_HOME"]) / "seed.txt"
            Path(runtime / "phosphor.seed").write_text(seeded.read_text() if seeded.is_file() else "", encoding="utf-8")

            s_wl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s_wl.bind(str(wl_path))
            s_wl.listen(5)

            s_ipc = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s_ipc.bind(str(ipc_path))
            s_ipc.listen(5)

            print(wl_name, flush=True)
            print(str(ipc_path), flush=True)

            running = True
            def stop(_sig, _frame):
                global running
                running = False
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            while running:
                time.sleep(0.05)
            s_wl.close()
            s_ipc.close()
            """
        ),
    )

    mock_phosphorctl = write_executable(
        bins / "phosphorctl",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, sys
            from pathlib import Path
            if "test.capture" in sys.argv:
                for arg in sys.argv:
                    if arg.startswith("pngPath="):
                        Path(arg.split("=", 1)[1]).write_bytes(b"PNG-MOCK")
            print(json.dumps({"argv": sys.argv[1:], "socket": os.environ.get("PHOSPHOR_SOCKET", "")}))
            """
        ),
    )

    mock_lambent = write_executable(
        bins / "lambent",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, signal, socket, time
            from pathlib import Path

            sock_path = Path(os.environ["LAMBENT_SOCKET"])
            runtime = Path(os.environ["XDG_RUNTIME_DIR"])
            Path(runtime / "lambent.env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")

            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(str(sock_path))
            s.listen(5)

            running = True
            def stop(_sig, _frame):
                global running
                running = False
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            while running:
                time.sleep(0.05)
            s.close()
            """
        ),
    )

    mock_lambentctl = write_executable(
        bins / "lambentctl",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, sys
            print(json.dumps({"argv": sys.argv[1:], "socket": os.environ.get("LAMBENT_SOCKET", "")}))
            """
        ),
    )

    mock_app = write_executable(
        bins / "mock-app",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, signal, time
            from pathlib import Path
            runtime = Path(os.environ["XDG_RUNTIME_DIR"])
            Path(runtime / "app.env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
            running = True
            def stop(_sig, _frame):
                global running
                running = False
            signal.signal(signal.SIGTERM, stop)
            while running:
                time.sleep(0.05)
            """
        ),
    )

    return {
        "phosphor": mock_phosphor,
        "phosphorctl": mock_phosphorctl,
        "lambent": mock_lambent,
        "lambentctl": mock_lambentctl,
        "app": mock_app,
    }


class NestedPhosphorLifecycleTests(unittest.TestCase):
    def test_full_mock_session_lifecycle(self) -> None:
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bins = root / "bins"
            session_dir = root / "sessions" / "s1"
            mocks = write_mocks(bins)
            mock_phosphor, mock_lambent, mock_app = mocks["phosphor"], mocks["lambent"], mocks["app"]
            seed = root / "seed"
            (seed / "config").mkdir(parents=True)
            (seed / "config" / "seed.txt").write_text("seeded before start", encoding="utf-8")

            env = os.environ.copy()
            env["AFTERGLOW_PANE_ID"] = "999"
            env["DISPLAY"] = ":99"
            env["WAYLAND_DISPLAY"] = "host-wayland-0"
            env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/host/bus"
            env["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/nonexistent/host/system_bus_socket"
            env["QT_QPA_PLATFORM"] = "xcb"
            env["DUMMY_SECRET_TOKEN"] = "do-not-write-to-env-sh"
            env["PHOSPHOR_VULKAN_VALIDATION"] = "1"

            start = subprocess.run(
                [
                    sys.executable,
                    str(TOOL_PATH),
                    "start",
                    "--session",
                    "test1",
                    "--dir",
                    str(session_dir),
                    "--phosphor-bin",
                    str(mock_phosphor),
                    "--phosphor-build",
                    str(bins),
                    "--lambent-bin",
                    str(mock_lambent),
                    "--lambent-build",
                    str(bins),
                    "--shell",
                    "--output",
                    "1280x720",
                    "--output",
                    "1280x720+1280,0",
                    "--app",
                    str(mock_app),
                    "--seed-home",
                    str(seed),
                    "--json",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if start.returncode != 0 and any(
                marker in start.stderr for marker in ("Operation not permitted", "Permission denied")
            ):
                self.skipTest(f"sandbox denied dbus-daemon socket bind: {start.stderr}")
            self.assertEqual(start.returncode, 0, f"start failed:\nstdout={start.stdout}\nstderr={start.stderr}")
            state = json.loads(start.stdout)

            try:
                # Verify env.sh does not leak host secrets.
                env_sh_text = (session_dir / "env.sh").read_text(encoding="utf-8")
                self.assertNotIn("DUMMY_SECRET_TOKEN", env_sh_text)
                self.assertNotIn("do-not-write-to-env-sh", env_sh_text)

                # Verify phosphor compositor environment and args.
                comp_env = json.loads((session_dir / "runtime" / "phosphor.env.json").read_text(encoding="utf-8"))
                comp_args = json.loads((session_dir / "runtime" / "phosphor.args.json").read_text(encoding="utf-8"))
                self.assertNotIn("QT_QPA_PLATFORM", comp_env)
                self.assertNotIn("AFTERGLOW_PANE_ID", comp_env)
                self.assertNotIn("DISPLAY", comp_env)
                self.assertNotIn("WAYLAND_DISPLAY", comp_env)
                self.assertEqual(comp_env["HOME"], str(session_dir / "home"))
                self.assertNotEqual(comp_env["DBUS_SESSION_BUS_ADDRESS"], env["DBUS_SESSION_BUS_ADDRESS"])
                self.assertIn("--backend=headless", comp_args)
                self.assertIn("--test-mode", comp_args)
                self.assertNotIn("--vulkan-validation", comp_args)
                self.assertNotIn("PHOSPHOR_VULKAN_VALIDATION", comp_env)
                self.assertIn("--no-xwayland", comp_args)
                self.assertIn("1280x720+1280,0", comp_args)
                # The seed was in the private HOME before the compositor started.
                self.assertEqual((session_dir / "runtime" / "phosphor.seed").read_text(), "seeded before start")
                # The session has an empty private system bus, never the host's.
                self.assertTrue(state["system_dbus_address"].startswith("unix:"))
                self.assertEqual(comp_env["DBUS_SYSTEM_BUS_ADDRESS"], state["system_dbus_address"])

                # Verify lambent environment.
                shell_env = json.loads((session_dir / "runtime" / "lambent.env.json").read_text(encoding="utf-8"))
                self.assertEqual(shell_env["QT_QPA_PLATFORM"], "wayland")
                self.assertEqual(shell_env["WAYLAND_DISPLAY"], "wayland-99")
                self.assertEqual(shell_env["PHOSPHOR_SOCKET"], state["phosphor_socket"])
                self.assertEqual(shell_env["DBUS_SESSION_BUS_ADDRESS"], state["dbus_address"])
                self.assertNotIn("AFTERGLOW_PANE_ID", shell_env)
                self.assertNotIn("DISPLAY", shell_env)
                self.assertEqual(shell_env["DBUS_SYSTEM_BUS_ADDRESS"], state["system_dbus_address"])
                self.assertIn(f"DBUS_SYSTEM_BUS_ADDRESS={state['system_dbus_address']}", env_sh_text.replace("'", ""))
                if shutil.which("dbus-send"):
                    # dbus-send --system talks to the address of DBUS_SYSTEM_BUS_ADDRESS
                    names = subprocess.run(
                        ["dbus-send", "--system", "--print-reply", "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus",
                         "org.freedesktop.DBus.ListNames"],
                        env={**env, "DBUS_SYSTEM_BUS_ADDRESS": state["system_dbus_address"]},
                        capture_output=True, text=True, timeout=10, check=True,
                    )
                    self.assertNotIn("NetworkManager", names.stdout)
                    self.assertNotIn("org.bluez", names.stdout)

                # Verify status --json.
                st = subprocess.run(
                    [sys.executable, str(TOOL_PATH), "status", "--session", "test1", "--dir", str(session_dir), "--json"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                status_data = json.loads(st.stdout)
                self.assertTrue(status_data["running"])
                self.assertTrue(status_data["compositor"]["running"])
                self.assertTrue(status_data["shell"]["running"])
                self.assertTrue(status_data["dbus"]["running"])
                self.assertTrue(status_data["system_dbus"]["running"])
                self.assertEqual(status_data["system_bus"], "private")
                self.assertEqual(len(status_data["apps"]), 1)
                self.assertTrue(status_data["apps"][0]["running"])

                # Verify capture and dump via mock phosphorctl.
                shot = root / "out.png"
                subprocess.run(
                    [
                        sys.executable,
                        str(TOOL_PATH),
                        "capture",
                        "--session",
                        "test1",
                        "--dir",
                        str(session_dir),
                        str(shot),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                self.assertEqual(shot.read_bytes(), b"PNG-MOCK")

                ctl = subprocess.run(
                    [
                        sys.executable,
                        str(TOOL_PATH),
                        "ctl",
                        "--session",
                        "test1",
                        "--dir",
                        str(session_dir),
                        "lambent",
                        "list",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                ctl_out = json.loads(ctl.stdout)
                self.assertIn("--socket", ctl_out["argv"])
                self.assertIn("list", ctl_out["argv"])

                # Verify run executes inside private environment.
                run_res = subprocess.run(
                    [
                        sys.executable,
                        str(TOOL_PATH),
                        "run",
                        "--session",
                        "test1",
                        "--dir",
                        str(session_dir),
                        "--",
                        sys.executable,
                        "-c",
                        "import json, os; print(json.dumps({'wl': os.environ.get('WAYLAND_DISPLAY'), 'ag': os.environ.get('AFTERGLOW_PANE_ID')}))",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                run_data = json.loads(run_res.stdout)
                self.assertEqual(run_data["wl"], "wayland-99")
                self.assertIsNone(run_data["ag"])

                # Verify shell restart replaces only shell PID.
                old_shell_pid = state["processes"]["shell"]["pid"]
                old_shell_start = state["processes"]["shell"]["pid_start"]
                subprocess.run(
                    [sys.executable, str(TOOL_PATH), "shell", "--session", "test1", "--dir", str(session_dir)],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                self.assertFalse(np.process_matches(old_shell_pid, old_shell_start))
            finally:
                stop = subprocess.run(
                    [
                        sys.executable,
                        str(TOOL_PATH),
                        "stop",
                        "--session",
                        "test1",
                        "--dir",
                        str(session_dir),
                        "--clean",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(stop.returncode, 0, stop.stderr)
                self.assertFalse(session_dir.exists())
                for key in ("compositor", "dbus", "system_dbus"):
                    rec = state["processes"][key]
                    self.assertFalse(np.process_matches(rec["pid"], rec["pid_start"]))

    def test_system_bus_modes_and_shell_build_choice(self) -> None:
        """--system-bus none and host (and --keep-system-bus) reach the processes and env.sh. shell takes
        --lambent-build and --build-dir over the binary of the session, and PATH follows the new lambent."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mocks = write_mocks(root / "bins")
            first, other, third = root / "first" / "bin", root / "other-build" / "bin", root / "super" / "bin"
            for folder in (first, other, third):
                for tool in ("lambent", "lambentctl"):
                    write_executable(folder / tool, mocks[tool].read_text())
            session_dir = root / "sessions" / "bus"
            base = [sys.executable, str(TOOL_PATH)]
            where = ["--session", "bus", "--dir", str(session_dir)]
            host_bus = "unix:path=/nonexistent/host/system_bus_socket"
            env = {**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": host_bus}
            for flags, expected in (
                (["--system-bus", "none"], np.no_system_bus_address(session_dir)),
                (["--system-bus", "host"], host_bus),
                (["--keep-system-bus"], host_bus),
            ):
                start = subprocess.run(
                    [*base, "start", *where, "--phosphor-bin", str(mocks["phosphor"]), "--lambent-bin",
                     str(first / "lambent"), "--shell", *flags, "--json"],
                    env=env, capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertEqual(start.returncode, 0, start.stderr)
                try:
                    state = json.loads(start.stdout)
                    self.assertIsNone(state["processes"]["system_dbus"], flags)
                    comp_env = json.loads((session_dir / "runtime" / "phosphor.env.json").read_text())
                    self.assertEqual(comp_env["DBUS_SYSTEM_BUS_ADDRESS"], expected, flags)
                    env_sh = (session_dir / "env.sh").read_text().replace("'", "")
                    self.assertIn(f"export DBUS_SYSTEM_BUS_ADDRESS={expected}", env_sh, flags)
                    if flags == ["--keep-system-bus"]:
                        shell = subprocess.run(
                            [*base, "shell", *where, "--lambent-build", str(root / "other-build")],
                            env=env, capture_output=True, text=True, timeout=30, check=True,
                        )
                        self.assertIn("in the given build directory", shell.stderr)
                        saved = json.loads((session_dir / "state.json").read_text())
                        self.assertEqual(saved["binaries"]["lambent"], str((other / "lambent").resolve()))
                        self.assertEqual(saved["binaries"]["lambentctl"], str((other / "lambentctl").resolve()))
                        # The new lambent's folder comes first in PATH, and the old one's is gone. The folder of
                        # phosphor stays.
                        self.assertEqual(saved["path_prepend"][0], str(other.resolve()))
                        self.assertNotIn(str(first.resolve()), saved["path_prepend"])
                        self.assertNotIn(str(first), saved["path_prepend"])
                        self.assertIn(str(mocks["phosphor"].parent.resolve()),
                                      [str(Path(d).resolve()) for d in saved["path_prepend"]])
                        again = subprocess.run(
                            [*base, "shell", *where], env=env, capture_output=True, text=True, timeout=30, check=True
                        )
                        self.assertIn(f"lambent: {(other / 'lambent').resolve()} (the binary of this session)",
                                      again.stderr)
                        moved = subprocess.run(
                            [*base, "shell", *where, "--build-dir", str(root / "super")],
                            env=env, capture_output=True, text=True, timeout=30, check=True,
                        )
                        self.assertIn("in --build-dir", moved.stderr)
                        saved = json.loads((session_dir / "state.json").read_text())
                        self.assertEqual(saved["binaries"]["lambent"], str((third / "lambent").resolve()))
                finally:
                    subprocess.run([*base, "stop", *where], env=env, capture_output=True, timeout=30, check=False)

    def test_demo_identity_session_in_bubblewrap(self) -> None:
        """Every process of a --demo-identity session sees the demo user, host, HOME and TZ."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")
        if not shutil.which("bwrap"):
            self.skipTest("bwrap not installed")
        if not np.usable_bwrap():
            self.skipTest("bwrap cannot make namespaces here")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mocks = write_mocks(root / "bins")
            session_dir = root / "sessions" / "id1"
            base = [sys.executable, str(TOOL_PATH)]
            # A session directory that names the account would leak it into every session variable: refused.
            user = pwd.getpwuid(os.getuid()).pw_name
            named = subprocess.run(
                [*base, "start", "--session", "id0", "--dir", str(root / f"-home-{user}-x" / "s"), "--phosphor-bin",
                 str(mocks["phosphor"]), "--demo-identity", "demo@stage"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertNotEqual(named.returncode, 0)
            self.assertIn("does not name the host account", named.stderr)
            self.assertIn("Leave out --dir", named.stderr)
            self.assertFalse((root / f"-home-{user}-x" / "s" / "state.json").exists())
            where = ["--session", "id1", "--dir", str(session_dir)]
            start = subprocess.run(
                [*base, "start", *where, "--phosphor-bin", str(mocks["phosphor"]), "--lambent-bin",
                 str(mocks["lambent"]), "--shell", "--demo-identity", "demo@stage", "--json"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(start.returncode, 0, f"start failed:\nstdout={start.stdout}\nstderr={start.stderr}")
            state = json.loads(start.stdout)
            try:
                self.assertTrue(state["processes"]["compositor"]["group"])
                self.assertEqual(state["tz"], "UTC")
                probe_cmd = 'id -un; hostname; cat /etc/hostname; echo "$HOME $USER $LOGNAME $TZ"; ls /home'
                run = subprocess.run(
                    [*base, "run", *where, "--", "sh", "-c", probe_cmd],
                    capture_output=True, text=True, timeout=30, check=True,
                )
                lines = run.stdout.splitlines()
                self.assertEqual(lines[:4], ["demo", "stage", "stage", "/home/demo demo demo UTC"])
                self.assertEqual(lines[4:], ["demo"])  # /home holds the private HOME only
                # The processes of the session share one /tmp, and /run/dbus hides the host system bus.
                subprocess.run([*base, "run", *where, "--", "sh", "-c", "echo shared > /tmp/np-shared"],
                               capture_output=True, text=True, timeout=30, check=True)
                shared = subprocess.run(
                    [*base, "run", *where, "--", "sh", "-c", "cat /tmp/np-shared; ls -A /run/dbus /media /mnt"],
                    capture_output=True, text=True, timeout=30, check=True,
                )
                self.assertEqual(shared.stdout.split(), ["shared", "/media:", "/mnt:", "/run/dbus:"])
                account = [w for w in (os.environ.get("HOME", ""), pwd.getpwuid(os.getuid()).pw_name) if len(w) >= 3]
                inside = subprocess.run(
                    [*base, "run", *where, "--", "sh", "-c", "env; echo ===; cat /proc/self/mountinfo"],
                    capture_output=True, text=True, timeout=30, check=True,
                ).stdout
                env_text, mountinfo = inside.split("===\n", 1)
                self.assertFalse([w for w in account if w in env_text], env_text)
                # The bind mount of the suite checkout at /opt/phosphor-works is the one line that names it.
                named = [ln for ln in mountinfo.splitlines() if any(w in ln for w in account)]
                self.assertTrue(all(ln.split()[4] == "/opt/phosphor-works" for ln in named), named)
                shell_env = json.loads((session_dir / "runtime" / "lambent.env.json").read_text(encoding="utf-8"))
                self.assertEqual((shell_env["USER"], shell_env["HOME"]), ("demo", "/home/demo"))
                # No variable names the host user or HOME (the session paths may hold the host name by chance).
                host_words = [w for w in (os.environ.get("HOME", ""), pwd.getpwuid(os.getuid()).pw_name) if len(w) >= 3]
                self.assertFalse([k for k, v in shell_env.items() if any(w in v for w in host_words)])

                bg = subprocess.run(
                    [*base, "run", *where, "--bg", "--name", "sleeper", "--", "sleep", "300"],
                    capture_output=True, text=True, timeout=30, check=True,
                )
                self.assertIn("started sleeper", bg.stdout)
                # The sandboxed compositor cannot see the host /tmp: the capture comes through the session dir.
                shot = root / "shots" / "id.png"
                cap = subprocess.run(
                    [*base, "capture", *where, str(shot)], capture_output=True, text=True, timeout=30, check=True
                )
                self.assertEqual(shot.read_bytes(), b"PNG-MOCK")
                self.assertIn(str(shot), cap.stdout)
                self.assertEqual(list((session_dir / "runtime").glob("capture-*.png")), [])
                app = json.loads((session_dir / "state.json").read_text())["processes"]["apps"][-1]
                self.assertTrue(app["group"])
                self.assertTrue(np.group_pids(app["pid"]))
            finally:
                stop = subprocess.run([*base, "stop", *where], capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(stop.returncode, 0, stop.stderr)
            # bwrap and the programs in it stopped together.
            for rec in (state["processes"]["compositor"], state["processes"]["shell"], app):
                self.assertFalse(np.record_alive(rec), rec)
                self.assertEqual(np.group_pids(rec["pid"]), [])


if __name__ == "__main__":
    unittest.main()
