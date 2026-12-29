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
import pty
import pwd
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from typing import Any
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


# Prints null when a session shows /dev/null, and each path that leads to a real light. It opens none of them.
LIGHTS_PROBE = (
    "test -c /dev/null && echo null; ls -d /dev/i2c-* /dev/drm_dp_aux* /dev/hidraw* /dev/usb /dev/bus /dev/uinput /dev/uhid /dev/input "
    "/sys/class/backlight/* /sys/class/leds/* 2>/dev/null; "
    "awk '$5 == \"/sys\" && $6 !~ /(^|,)ro(,|$)/' /proc/self/mountinfo; true"
)


def make_lights(root: Path) -> list[Path]:
    """Plain files below root that stand for the lights of a host, and the files that can change one."""
    lights = [root / "dev" / n for n in ("i2c-7", "drm_dp_aux0", "hidraw3", "usb/hiddev0", "bus/ddcci/7")]
    lights += [root / "dev" / n for n in ("uinput", "uhid", "input/event0", "bus/usb/001/002")]
    lights += [root / "sys/class" / n / "brightness" for n in ("backlight/panel", "leds/x:kbd_backlight-1")]
    for path in [*lights, root / "dev/dri/renderD128", root / "dev/null", root / "dev/ttyS0"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("50")
    (root / "dev/log").symlink_to("/run/log")
    return lights


def require_namespaces(case: unittest.TestCase, folder: str) -> None:
    """Skip the test when the kernel refuses a mount in a new user namespace. The probe is another program, so a
    defect of the tool cannot skip the test."""
    probe = ["unshare", "--user", "--map-root-user", "--mount", "mount", "-t", "tmpfs", "none", folder]
    if not shutil.which("unshare") or subprocess.run(probe, capture_output=True, check=False).returncode:
        case.skipTest("the kernel refuses namespaces here")


class NestedPhosphorUnitTests(unittest.TestCase):
    def test_a_session_without_a_sandbox_shows_no_real_light(self) -> None:
        """A process of a session finds no device that leads to a light, and cannot write /sys. The host here is a
        folder of plain files, so the test opens no real device."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "host"
            lights = make_lights(root)
            (root / "sys/power").mkdir()
            require_namespaces(self, tmp)

            def launch(state: dict[str, Any], *cmd: str) -> list[str]:
                with mock.patch.object(np, "HOST_ROOT", str(root)):
                    return np.prepare_launch(state, list(cmd), {})[0]

            script = (
                f"cd {root}; ls dev; ls sys/class/backlight sys/class/leds; "
                f"for f in {' '.join(str(p) for p in lights)}; do test -e $f && echo shown $f; done; "
                "touch sys/power/x 2>/dev/null && echo wrote sys; id -u; grep CapEff /proc/self/status; "
                "readlink /proc/self/ns/user"
            )
            quiet: dict[str, Any] = {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True,
                                     "timeout": 30, "check": False}
            for bus in ("private", "host"):
                out = subprocess.run(launch({"system_bus": bus}, "/bin/sh", "-c", script), **quiet)
                words = out.stdout.split()
                self.assertEqual(words[:8], ["core", "dri", "fd", "log", "null", "ptmx", "pts", "stderr"], out)
                self.assertNotIn("shown", words, out.stdout)
                self.assertNotIn("wrote", words, out.stdout)
                self.assertEqual(words[-4:-1], [str(os.getuid()), "CapEff:", "0" * 16])
            self.assertEqual({p.read_text() for p in lights}, {"50"})

            # A current folder in the host's /dev or /sys does not keep it open
            for folder, name in (("dev", "i2c-7"), ("dev/usb", "hiddev0"), ("sys/class/backlight", "panel"),
                                 ("sys/class/backlight/panel", "brightness")):
                out = subprocess.run(launch({}, "/bin/sh", "-c", f"ls -d {name} 2>/dev/null || echo hidden"),
                                     cwd=root / folder, **quiet)
                self.assertEqual(out.stdout, "hidden\n", folder)

            # A device that the host removes during the start does not stop the program
            shown, link_target = np.shown_devices, np._link_target
            with mock.patch.object(np, "shown_devices", lambda dev: [*shown(dev), "gone"]), \
                    mock.patch.object(np, "_terminal_name", return_value=""), \
                    mock.patch.object(np, "HOST_ROOT", str(root)):
                self.assertEqual(np._light_namespaces_error(str(root), 0, 0), "")
                self.assertNotIn("/dev/gone", np._device_binds())
            # The same when the device vanishes between the look at the link and the mount
            with mock.patch.object(np, "shown_devices", lambda dev: [*shown(dev), "gone"]), \
                    mock.patch.object(np, "_terminal_name", return_value=""), \
                    mock.patch.object(np, "_link_target", lambda path: link_target(path) or ""):
                self.assertEqual(np._light_namespaces_error(str(root), 0, 0), "")

            # A later process joins the user namespace of the session bus, so it can look into the bus.
            with subprocess.Popen(launch({}, "/bin/sh", "-c", "echo ready; exec sleep 30"),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as bus_proc:
                try:
                    bus_proc.stdout.readline()
                    state = {"processes": {"dbus": np.record_process(bus_proc, name="dbus", cmd=[])}}
                    look = f"cd {root}; ls dev; readlink /proc/{bus_proc.pid}/exe || echo refused"
                    out = subprocess.run(launch(state, "/bin/sh", "-c", look), **quiet)
                    self.assertIn("renderD128", os.listdir(root / "dev/dri"))
                    self.assertNotIn("refused", out.stdout)
                    self.assertIn("/", out.stdout)  # the path of the program of the bus
                    self.assertNotIn("i2c-7", out.stdout)
                finally:
                    bus_proc.kill()

    def test_a_program_in_a_terminal_keeps_it(self) -> None:
        """The host's /dev/pts is not in the new /dev, so the terminal of the caller is at /dev/console."""
        with tempfile.TemporaryDirectory() as tmp:
            require_namespaces(self, tmp)
        cmd = np.prepare_launch({}, ["/bin/sh", "-c", "tty; echo typed > /dev/tty"], {})[0]
        pid, terminal = pty.fork()
        if pid == 0:
            os.execv(cmd[0], cmd)
        text = b""
        try:
            while chunk := os.read(terminal, 1000):
                text += chunk
        except OSError:
            pass  # the program ended
        os.close(terminal)
        os.waitpid(pid, 0)
        self.assertEqual(text.split(), [b"/dev/console", b"typed"])

    def test_a_program_does_not_start_when_a_light_cannot_be_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lights = make_lights(root)
            args = [str(root), "private", "0", "0", "/usr/bin/true"]
            with mock.patch.object(np, "_light_namespaces_error", return_value="refused"), \
                    mock.patch.object(np, "_exec_program") as run:
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(np.hide_lights(args), 1)
                run.assert_not_called()
                for path in lights:
                    self.assertIn(str(path), err.getvalue())
                # A device that is open for reading only takes the DDC calls too
                with mock.patch.object(np.os, "access", lambda _path, mode: mode == os.R_OK):
                    self.assertEqual(np.reachable_lights(str(root), False), sorted(str(p) for p in lights[:5]))
                # logind on the host's system bus writes a brightness that the user cannot write
                with mock.patch.object(np.os, "access", return_value=False):
                    self.assertEqual(np.reachable_lights(str(root), False), [])
                    self.assertEqual(np.reachable_lights(str(root), True), [str(p) for p in lights[-2:]])
                    np.hide_lights(args)
                run.assert_called_once_with(["/usr/bin/true"])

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
                "PHOSPHOR_PLACEMENT_SOCKET": "/run/user/1000/phosphor-placement-wayland-0.sock",
                "PHOSPHOR_APPEARANCE_SOCKET": "/run/user/1000/phosphor-appearance.sock",
                "PHOSPHOR_VULKAN_VALIDATION": "1",
                "PHOSPHOR_PRIVATE_SESSION_BUS": "unix:path=/run/user/1000/bus",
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
                "PHOSPHOR_PLACEMENT_SOCKET",
                "PHOSPHOR_APPEARANCE_SOCKET",
                "PHOSPHOR_PRIVATE_SESSION_BUS",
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
                "--session-bus",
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
        # Phosphor ignores --session-bus without --test-mode and warns about it.
        self.assertNotIn("--session-bus", bare)
        self.assertNotIn("--no-xwayland", bare)
        self.assertIn("--vulkan-validation", bare)
        self.assertEqual(bare[-1], "--x")

        older = np.build_compositor_command("/b/phosphor", "headless", [], session_bus=False)
        self.assertIn("--test-mode", older)
        self.assertNotIn("--session-bus", older)

    def test_only_a_bus_in_the_session_directory_is_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_dir = Path(tmp) / "a session"
            runtime = session_dir / "runtime"
            runtime.mkdir(parents=True)
            host_bus = Path(tmp) / "bus"
            host_bus.touch()
            (runtime / "dbus-own").touch()
            (runtime / "dbus-link").symlink_to(host_bus)
            escaped = str(runtime).replace(" ", "%20")
            np.require_private_session_bus(f"unix:path={escaped}/dbus-own,guid=12ab", session_dir)
            for address in (
                "",
                "unix:path=/run/user/1000/bus",
                f"unix:path={host_bus}",
                f"unix:path={escaped}/../../bus",
                f"unix:path={escaped}/dbus-link",
                f"unix:path={escaped}/dbus-own;unix:path=/run/user/1000/bus",
                "unix:abstract=/tmp/dbus-own",
                "tcp:host=localhost,port=1",
            ):
                with self.subTest(address=address), self.assertRaises(np.HarnessError):
                    np.require_private_session_bus(address, session_dir)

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

    def test_sandbox_shows_an_allowlist_of_host_folders(self) -> None:
        """The sandbox shows the same host folders for every account and host. The names of the host's other
        folders (/opt, /srv, /var, other HOME folders) cannot matter, because none of them shows."""
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / "host"
            for d in ("usr/lib", "etc", "lib64", "bin", "sys", "srv/u", "var/home/u", "var/lib/jenkins", "opt/u",
                      "opt/my-box-sdk", "opt/runner-cache", "opt/lib-sdk", "run/dbus", "run/udev", "run/systemd/resolve",
                      "run/media/u", "run/u-x", "home/u", "media", "mnt", "nix/store", "nix/var/nix/profiles/per-user/u",
                      "etc/profiles/per-user/u", "var/cache/fontconfig"):
                (host / d).mkdir(parents=True)
            (host / "lib").symlink_to("usr/lib")
            (host / "etc" / "resolv.conf").symlink_to("../run/systemd/resolve/stub-resolv.conf")
            (host / "run" / "systemd" / "resolve" / "stub-resolv.conf").write_text("nameserver 127.0.0.53\n")
            for name in ("passwd", "passwd-", "hosts", "subgid-", "machine-id"):
                (host / "etc" / name).write_text("")
            make_lights(host)
            suite = Path(tmp) / "suite"
            suite.mkdir()
            session_dir = Path(tmp) / "session"
            ident = session_dir / "identity"

            def mounts(words: list[str], system_bus: str = "private", **more: Any) -> list[str]:
                state = {"session_dir": str(session_dir), "system_bus": system_bus, "identity": {
                    "user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": str(suite),
                    "account_words": words}, **more}
                with mock.patch.object(np, "HOST_ROOT", str(host)), mock.patch.object(np.os, "getcwd", return_value="/srv/u"):
                    return np.wrap_identity(state, ["/usr/bin/true"])

            h = str(host)
            expected = [
                "/usr/bin/bwrap", "--unshare-user", "--unshare-pid",
                "--bind", f"{h}/usr", "/usr", "--bind", f"{h}/etc", "/etc", "--bind", f"{h}/bin", "/bin",
                "--symlink", "usr/lib", "/lib", "--bind", f"{h}/lib64", "/lib64", "--bind", f"{h}/nix/store", "/nix/store",
                "--ro-bind", f"{h}/sys", "/sys", "--bind", f"{h}/run/udev", "/run/udev",
                "--bind", f"{h}/run/systemd/resolve", "/run/systemd/resolve",
                "--tmpfs", "/etc/profiles/per-user",
                # No i2c, DisplayPort AUX, hidraw, usb or bus node, and no light in /sys/class.
                "--dev", "/dev", "--dev-bind-try", f"{h}/dev/dri", "/dev/dri", "--symlink", "/run/log", "/dev/log",
                "--dev-bind-try", f"{h}/dev/null", "/dev/null",
                "--tmpfs", "/sys/class/backlight", "--tmpfs", "/sys/class/leds",
                "--proc", "/proc", "--bind", str(session_dir / "tmp"), "/tmp",
                "--tmpfs", "/var", "--dir", "/var/tmp", "--symlink", "../run", "/var/run", "--symlink", "../run/lock",
                "/var/lock", "--ro-bind", f"{h}/var/cache/fontconfig", "/var/cache/fontconfig",
                "--ro-bind", str(ident / "machine-id"), "/var/lib/dbus/machine-id",
                "--ro-bind", str(suite), "/opt/phosphor-works", "--bind", str(session_dir), str(session_dir),
                "--bind", str(session_dir / "home"), "/home/demo",
                "--ro-bind", str(ident / "passwd"), "/etc/passwd", "--ro-bind", str(ident / "group"), "/etc/group",
                "--ro-bind", str(ident / "hostname"), "/etc/hostname", "--ro-bind", str(ident / "passwd-"), "/etc/passwd-",
                "--ro-bind", str(ident / "hosts"), "/etc/hosts", "--ro-bind", str(ident / "subgid-"), "/etc/subgid-",
                "--ro-bind", str(ident / "machine-id"), "/etc/machine-id",
                "--unshare-uts", "--hostname", "stage", "--chdir", "/home/demo", "--", "/usr/bin/true",
            ]
            layouts = (["u", "/home/u"], ["u", "/var/home/u"], ["jenkins", "/var/lib/jenkins"], ["u", "/opt/u"],
                       ["lib", "/home/lib"], ["/home/phosphor"], ["my-box", "/home/my-box"],
                       ["u", "/home/u", "my-box"], [])
            for words in layouts:
                self.assertEqual(mounts(words), expected, words)
            # The host system bus adds /run/dbus, and nothing else.
            with_bus = mounts(["u", "/home/u"], "host")
            at = with_bus.index("/run/udev") + 1
            self.assertEqual(with_bus[at : at + 3], ["--bind", f"{h}/run/dbus", "/run/dbus"])
            self.assertEqual(with_bus[:at] + with_bus[at + 3 :], expected)
            # Session processes see the holder's command line, so it shows only HOLDER_PATHS.
            state = {"session_dir": str(session_dir), "identity": {"user": "demo", "host": "stage",
                     "bwrap": "/usr/bin/bwrap", "suite_root": str(suite), "account_words": ["u"]}}
            with mock.patch.object(np, "HOST_ROOT", str(host)):
                holder = np.wrap_identity(state, ["/usr/bin/sleep", "infinity"], holder=True)
            # It has no environment, no /etc, no /sys and no session path, and the demo host name.
            self.assertEqual(holder, [
                "/usr/bin/bwrap", "--unshare-user", "--unshare-pid", "--clearenv", "--bind", f"{h}/usr", "/usr",
                "--bind", f"{h}/bin", "/bin", "--symlink", "usr/lib", "/lib", "--bind", f"{h}/lib64", "/lib64",
                "--bind", f"{h}/nix/store", "/nix/store", "--unshare-uts", "--hostname", "stage", "--chdir", "/",
                "--", "/usr/bin/sleep", "infinity"])
            # A later process joins the namespaces of the session's holder, through the harness itself.
            joined = mounts(["u"], namespaces={"pid": 4321, "pid_start": 99})
            self.assertEqual(joined[:6], [sys.executable, "-I", str(TOOL_PATH), np.JOIN_OPTION, "4321", "99"])
            self.assertEqual(joined[6:11], ["/usr/bin/bwrap", "--userns", "{userns}", "--pidns", "{pidns}"])
            closer = ["/bin/sh", "-c", np.CLOSER_SCRIPT, "sh"]
            self.assertEqual(joined[11:], expected[3:-1] + closer + ["/usr/bin/true"])
            # resolv.conf directly in /run shows alone, and one in /run/user does not show. Nor does /run itself.
            resolv = host / "etc" / "resolv.conf"
            for target, shown in (("../run/resolv.conf", ["--ro-bind", f"{h}/run/resolv.conf", "/run/resolv.conf"]),
                                  ("../run/user/1000/resolv.conf", None)):
                (host / target[3:]).parent.mkdir(parents=True, exist_ok=True)
                (host / target[3:]).write_text("")
                resolv.unlink()
                resolv.symlink_to(target)
                cmd = mounts(["u"])
                self.assertNotIn("/run", cmd)
                self.assertNotIn("/run/systemd/resolve", cmd)
                self.assertNotIn("/run/user/1000/resolv.conf", cmd)
                self.assertNotIn("/run/user/1000", cmd)
                if shown:
                    at = cmd.index("/run/resolv.conf") - 2
                    self.assertEqual(cmd[at : at + 3], shown)
            # Fedora Atomic links /usr/local into /var, which is empty in the sandbox. So that folder shows.
            (host / "var" / "usrlocal").mkdir()
            (host / "usr" / "local").symlink_to("../var/usrlocal")
            cmd = mounts(["u"])
            at = cmd.index("/var/usrlocal") - 2
            self.assertEqual(cmd[at : at + 3], ["--bind", f"{h}/var/usrlocal", "/var/usrlocal"])
            self.assertGreater(at, cmd.index("/var") - 1)  # after the tmpfs over /var, which would hide it

    def test_account_names_match_whole_names_only(self) -> None:
        words = ["lib", "/home/lib"]
        self.assertFalse(np.path_names_account("/usr/lib/qt6/plugins", words))
        self.assertTrue(np.path_names_account("/opt/lib-sdk/plugins", words))
        self.assertTrue(np.path_names_account("/home/lib/.local/bin", words))
        self.assertTrue(np.path_names_account("/home", ["/home/lib"]))  # it holds HOME
        self.assertFalse(np.path_names_account("/", ["/home/lib"]))
        self.assertFalse(np.text_names_account("rules=lib*=true", ["/home/someone", "someone"]))
        self.assertTrue(np.text_names_account("suppressions=/home/someone/x.supp", ["/home/someone", "someone"]))
        self.assertTrue(np.text_names_account("file:///home/someone/x", ["/home/someone"]))
        self.assertFalse(np.text_names_account("/home/someone2/x", ["/home/someone"]))  # another account
        self.assertTrue(np.text_names_account("ann.smith@example.org", ["ann"]))
        self.assertFalse(np.text_names_account("channel=7", ["ann"]))
        # Names with _ . or - match as a whole, in paths and text, and so does a host name
        for user in ("john_doe", "john.doe", "ann-marie"):
            words_u = [user, f"/home/{user}"]
            self.assertTrue(np.path_names_account(f"/opt/{user}-cache", words_u), user)
            self.assertTrue(np.path_names_account(f"/tmp/{user}-x/session", words_u), user)
            self.assertTrue(np.text_names_account(f"{user}@example.org", words_u), user)
            self.assertFalse(np.path_names_account(f"/opt/x{user}", words_u), user)
        self.assertTrue(np.text_names_account("/srv/my-box/plugins", ["my-box"]))
        self.assertTrue(np.text_names_account("root@my-box", ["my-box"]))
        self.assertFalse(np.text_names_account("/srv/my-boxes", ["my-box"]))
        # A common folder name in a path never names the account, at any depth. Outside a path, it does.
        for path in ("/run/opengl-driver/lib", "/nix/store/abc-mesa/lib", "/var/lib/x", "/opt/lib"):
            self.assertFalse(np.path_names_account(path, ["lib"]), path)
        for text in ("file:///usr/lib/x", "@/usr/lib", "(/usr/lib)", "a=/usr/lib,b"):
            self.assertFalse(np.text_names_account(text, ["lib"]), text)
        self.assertTrue(np.text_names_account("dev@example.org", ["dev"]))
        self.assertTrue(np.text_names_account("/opt/dev-tools", ["dev"]))
        # Names match in any case, and URL-encoded text is decoded
        self.assertTrue(np.text_names_account("BOX", ["box"]))
        self.assertTrue(np.text_names_account("/srv/Box/x", ["box"]))
        self.assertTrue(np.text_names_account("file=%2Fhome%2Fsomeone%2Fx", ["/home/someone"]))
        self.assertTrue(np.text_names_account("QT_someone_DIR", ["someone"]))
        # The scratchpad of an agent names the account in one folder name
        self.assertTrue(np.path_names_account("/tmp/claude-1000/-home-someone-Projects/s", ["someone", "/home/someone"]))
        # The sandbox of a user named lib keeps /usr/lib/qt6/plugins in QT_PLUGIN_PATH. wrap_identity makes the
        # session's tmp folder, so the session folder is a temporary one.
        session = self.enterContext(tempfile.TemporaryDirectory())
        state = {"session_dir": session, "identity": {
            "user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": "/nonexistent/suite",
            "account_words": words}}
        _cmd, out = np.prepare_launch(state, ["/usr/bin/true"], {"QT_PLUGIN_PATH": "/usr/lib/qt6/plugins:/opt/lib-x"})
        self.assertEqual(out["QT_PLUGIN_PATH"], "/usr/lib/qt6/plugins")

    def test_identity_words(self) -> None:
        """The words hold HOME as written and resolved, the host name with and without its domain, and no name of
        the suite."""
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp).resolve() / "var" / "home" / "ann"
            real.mkdir(parents=True)
            link = Path(tmp).resolve() / "home-ann"
            link.symlink_to(real)
            host_env = {"HOME": f"{link}/", "USER": "ann", "LOGNAME": "ann"}
            with mock.patch.object(np.pwd, "getpwuid", side_effect=KeyError), \
                    mock.patch.object(np.socket, "gethostname", return_value="box.example.org"):
                words = np.host_identity_words(host_env)
            self.assertEqual(sorted(words), sorted(["ann", str(link), str(real), "box.example.org", "box"]))
            self.assertTrue(np.text_names_account("/srv/box/x", words))
            with mock.patch.object(np.pwd, "getpwuid", side_effect=KeyError), \
                    mock.patch.object(np.socket, "gethostname", return_value="phosphor"):
                words = np.host_identity_words({"HOME": "/home/phosphor", "USER": "phosphor"})
            self.assertEqual(words, ["/home/phosphor"])
        # A suite path does not name a user or host called phosphor, but the rest of a value can. wrap_identity
        # makes the session's tmp folder, so the session folder is a temporary one.
        session = self.enterContext(tempfile.TemporaryDirectory())
        state = {"session_dir": session, "identity": {
            "user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": "/srv/pw",
            "account_words": ["my-box", "/home/u"]}}
        _cmd, out = np.prepare_launch(state, ["/usr/bin/true"], {
            "QT_PLUGIN_PATH": "/srv/pw/build/plugins:/srv/my-box/plugins", "ASAN_OPTIONS": "suppressions=/srv/pw/a.supp",
            "QT_X": "/srv/my-box/x"})
        self.assertEqual(out["QT_PLUGIN_PATH"], "/opt/phosphor-works/build/plugins")
        self.assertEqual(out["ASAN_OPTIONS"], "suppressions=/opt/phosphor-works/a.supp")
        self.assertNotIn("QT_X", out)
        # The new path lists count entry by entry
        _cmd, out = np.prepare_launch(state, ["/usr/bin/true"], {
            "XDG_DATA_DIRS": "/usr/share:/srv/my-box/share", "VK_ICD_FILENAMES": "/srv/my-box/icd.json"})
        self.assertEqual(out, {"XDG_DATA_DIRS": "/usr/share"})
        # The names of the variables that the harness writes never count, so an account named user or a host
        # named path, data or rules keeps them. A host variable of a prefix (QT_<name>) can name the account.
        for word in ("user", "path", "data", "rules"):
            host_env = {"PATH": "/usr/bin", "LANG": "C", "USER": "user", "QT_X_" + word.upper(): "1"}
            with mock.patch.object(np, "host_identity_words", return_value=[word]):
                env = np.build_private_env(host_env, Path("/run/user/1000/s"), identity={
                    "user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": "/srv/pw"})
            self.assertNotIn("QT_X_" + word.upper(), env, word)
            word_state = {"session_dir": session, "identity": {**state["identity"], "account_words": [word]}}
            _cmd, out = np.prepare_launch(word_state, ["/usr/bin/true"], env)
            for key in ("USER", "PATH", "XDG_DATA_DIRS", "QT_LOGGING_RULES", "LANG"):
                self.assertEqual(out.get(key), env[key], (word, key))
        env = np.build_private_env(
            {"QT_SOMEONE": "1", "QT_OK": "1", "XDG_DATA_DIRS": "/usr/share:/etc/profiles/per-user/someone/share",
             "XDG_CONFIG_DIRS": "/etc/xdg:/srv/someone/xdg", "USER": "someone", "HOME": "/home/someone"},
            Path("/run/user/1000/s"), identity={"user": "demo", "host": "stage", "bwrap": "", "suite_root": ""})
        self.assertNotIn("QT_SOMEONE", env)
        self.assertEqual(env["QT_OK"], "1")
        self.assertEqual((env["XDG_DATA_DIRS"], env["XDG_CONFIG_DIRS"]), ("/usr/share", "/etc/xdg"))
        # Without account words in the state, prepare_launch takes host_identity_words, with the host name
        bare = {"session_dir": session,
                "identity": {k: v for k, v in state["identity"].items() if k != "account_words"}}
        with mock.patch.object(np.socket, "gethostname", return_value="my-box"):
            _cmd, out = np.prepare_launch(bare, ["/usr/bin/true"], {"QT_A": "root@my-box", "QT_B": "1"})
        self.assertEqual(out, {"QT_B": "1"})
        # pw_dir counts as a HOME
        entry = mock.Mock(pw_name="ann", pw_dir="/var/home/ann")
        with mock.patch.object(np.pwd, "getpwuid", return_value=entry):
            self.assertIn("/var/home/ann", np.host_account_words({"HOME": "/home/ann"}))
        state["identity"]["account_words"] = ["works"]  # a word in SANDBOX_SUITE itself
        _cmd, out = np.prepare_launch(state, ["/usr/bin/true"], {
            "QT_PLUGIN_PATH": "/srv/pw/build/plugins", "ASAN_OPTIONS": "suppressions=/srv/pw/a.supp"})
        self.assertEqual(out["QT_PLUGIN_PATH"], "/opt/phosphor-works/build/plugins")
        self.assertEqual(out["ASAN_OPTIONS"], "suppressions=/opt/phosphor-works/a.supp")

    def test_a_library_in_a_refused_folder_is_a_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sdk = root / "someone-sdk" / "lib"
            ok = root / "sdk" / "lib"
            binary = write_elf(root / "suite" / "bin" / "app", ["libSdk.so"], str(sdk))
            write_elf(sdk / "libSdk.so", [], "")
            with self.assertRaises(np.HarnessError) as caught:
                np.library_dirs(binary, root / "suite", lambda folder: False, lambda folder: folder == sdk)
            self.assertIn("libSdk.so", str(caught.exception))
            self.assertEqual(np.library_dirs(binary, root / "suite", lambda folder: False), [sdk])
            self.assertEqual(np.library_dirs(binary, root / "suite", lambda folder: True), [])  # a system folder
            # A refused RUNPATH folder that gives no library stays out of the list, and is no error
            other = write_elf(root / "suite" / "bin" / "other", ["libOk.so"], f"{sdk}:{ok}")
            write_elf(ok / "libOk.so", [], "")
            self.assertEqual(np.library_dirs(other, root / "suite", lambda folder: False, lambda folder: folder == sdk), [ok])

    def test_bind_refusals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            session = root / "s"
            state = {"session_dir": str(session), "identity": {
                "user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap", "suite_root": str(root / "suite"),
                "account_words": ["someone", "/home/someone"], "binds": ["/srv/data"]}}
            identity = state["identity"]
            for path in ("/usr/lib", "/lib64/x", "/srv/data/x"):
                self.assertTrue(np.sandbox_shows(path, state), path)
            for path in ("/opt/sdk/lib", "/var/lib", "/run/dbus", "/srv", "/usrx", "/home/demo", "/proc/1", "/nix/var",
                         "/dev/bus", "/sys/class/leds"):
                self.assertFalse(np.sandbox_shows(path, state), path)
            self.assertTrue(np.sandbox_shows("/run/dbus", {**state, "system_bus": "host"}))
            # /, the folders of the sandbox and those above them, the refused roots, and names of the account
            for path in ("/", "/opt", "/tmp", "/var", "/run", "/run/user", "/run/user/1000", "/home/other/lib",
                         "/media/x", "/run/media/y", "/opt/someone-sdk/lib", "/opt/phosphor-works/lib",
                         "/tmp/someone/x", "/proc", "/dev", "/dev/bus", "/sys", "/sys/class/leds", str(root),
                         "/etc", "/etc/profiles/per-user/u", "/nix", "/nix/var/nix/profiles"):
                self.assertTrue(np.bind_refused(path, identity, str(session)), path)
            self.assertFalse(np.sandbox_shows("/etc/profiles/per-user/u/lib", state))  # a tmpfs covers it
            for path in ("/tmp/build/lib", "/opt/sdk/lib", "/run/user/1000/s", "/srv/x", "/var/lib/x", "/dev/shm/x"):
                self.assertFalse(np.bind_refused(path, identity, str(session)), path)
            # A link counts with its target too, because the mount table shows the target.
            link = root / "build-link"
            link.symlink_to("/home")
            self.assertTrue(np.bind_refused(str(link), identity))
            # A program outside the suite shows with its folder, or alone when the folder cannot show
            tool = root / "tools" / "tool"
            tool.parent.mkdir()
            tool.write_text("")
            cmd = np.wrap_identity(state, [str(tool)])
            at = cmd.index(str(tool.parent))
            self.assertEqual(cmd[at - 1 : at + 2], ["--bind", str(tool.parent), str(tool.parent)])
            with mock.patch.object(np, "bind_refused", side_effect=lambda p, *_: p == str(tool.parent)):
                cmd = np.wrap_identity(state, [str(tool)])
            at = cmd.index(str(tool))
            self.assertEqual(cmd[at - 1 : at + 2], ["--ro-bind", str(tool), str(tool)])
            self.assertNotIn(str(tool.parent), cmd)
            # A program directly in /tmp shows alone, never the host /tmp
            with tempfile.NamedTemporaryFile(dir="/tmp", prefix="np-prog-") as prog:
                cmd = np.wrap_identity(state, [prog.name])
                at = cmd.index(prog.name)
                self.assertEqual(cmd[at - 1 : at + 2], ["--ro-bind", prog.name, prog.name])
                self.assertEqual([cmd[k + 1] for k, a in enumerate(cmd) if a == "--bind" and cmd[k + 2] == "/tmp"],
                                 [str(session / "tmp")])
            # A program in a refused folder is a clear error, even when the folder does not exist
            for program in ("/opt/someone-sdk/bin/tool", "/opt/phosphor-works/bin/tool", "/home/x/tool"):
                with self.assertRaises(np.HarnessError, msg=program) as caught:
                    np.wrap_identity(state, [program])
                self.assertIn("/run/media", str(caught.exception))
            # A bind inside the session directory is no bind of its own, because the session directory shows.
            sock = session / "runtime" / "x.sock"
            sock.parent.mkdir(parents=True)
            sock.write_text("")
            cmd = np.wrap_identity(state, ["/usr/bin/true"], [str(sock)])
            self.assertNotIn(str(sock), cmd)
            # The caller's folder shows only when the sandbox shows it and its path names no account
            named = root / "someone-data"
            named.mkdir()
            shown_state = {**state, "identity": {**identity, "binds": [str(root)]}}
            self.assertEqual(np.sandbox_cwd(str(named), shown_state, "/home/demo"), "/home/demo")
            self.assertEqual(np.sandbox_cwd(str(tool.parent), shown_state, "/home/demo"), str(tool.parent))
            self.assertEqual(np.sandbox_cwd(str(tool.parent), state, "/home/demo"), "/home/demo")
            # The session directory is not /tmp or the runtime folder, holds no sandbox folder and names no account.
            for path in ("/tmp", "/run/user/1000", "/", "/opt", "/home/x/s", "/tmp/someone/s"):
                self.assertTrue(np.bind_refused(path, identity), path)
            for path in ("/tmp/s", "/run/user/1000/phosphor-nested-x"):
                self.assertFalse(np.bind_refused(path, identity), path)

    def test_holder_start_waits_for_its_sleep(self) -> None:
        """start_session_namespaces returns when the holder's PID 1 has started sleep, and an early exit is an
        error with the tail of sandbox.log."""
        with tempfile.TemporaryDirectory() as tmp:
            state = {"session_dir": tmp, "identity": {"user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap",
                                                      "suite_root": tmp, "account_words": []}}
            polls: list[int] = []

            def children(pid: int) -> list[str]:
                if pid == 100:
                    return ["101"]
                polls.append(pid)
                return [] if len(polls) < 3 else ["102"] if len(polls) < 5 else ["102", "103"]

            proc = mock.Mock(pid=100)
            proc.poll.return_value = None
            started: list[list[str]] = []

            def popen(cmd: list[str], **_kw: Any) -> mock.Mock:
                started.append(cmd)
                return proc

            with mock.patch.object(np.subprocess, "Popen", side_effect=popen), \
                    mock.patch.object(np, "holder_sleep", return_value="/sentinel/bin/sleep") as found, \
                    mock.patch.object(np, "_children", side_effect=children), \
                    mock.patch.object(np.os, "readlink", side_effect=lambda p: "other" if "101" in p else "own"), \
                    mock.patch.object(np, "_comm", side_effect=lambda pid: {102: "bwrap", 103: "sleep"}[pid]), \
                    mock.patch.object(np, "proc_start_time", return_value=7), mock.patch.object(np.time, "sleep"):
                np.start_session_namespaces(state)
            self.assertEqual(len(polls), 5)  # a child that is not sleep is not ready
            self.assertEqual(state["namespaces"], {"pid": 101, "pid_start": 7})
            # The holder runs the sleep that holder_sleep finds on PATH
            found.assert_called_once_with(os.environ.get("PATH", ""))
            self.assertEqual(started[0][started[0].index("--") + 1:], ["/sentinel/bin/sleep", "infinity"])
            proc.poll.return_value = 1
            with mock.patch.object(np.subprocess, "Popen", return_value=proc), \
                    mock.patch.object(np, "stop_recorded_process"), mock.patch.object(np, "proc_start_time"):
                with mock.patch.object(np, "_tail_file", return_value="bwrap: No permissions"):
                    with self.assertRaises(np.HarnessError) as caught:
                        np.start_session_namespaces(state)
            self.assertIn("bwrap: No permissions", str(caught.exception))
            # The function resolves the folder and the target of sleep, and the holder must show both. The
            # returned path keeps the name sleep, so a multicall program (NixOS, busybox) works.
            store = Path(tmp).resolve() / "store"
            (store / "coreutils" / "bin").mkdir(parents=True)
            (store / "coreutils" / "bin" / "coreutils").write_text("")
            (store / "coreutils" / "bin" / "coreutils").chmod(0o755)
            (store / "coreutils" / "bin" / "sleep").symlink_to("coreutils")
            (Path(tmp) / "sw").symlink_to(store / "coreutils" / "bin")
            (Path(tmp) / "home-bin").mkdir()
            (Path(tmp) / "home-bin" / "sleep").symlink_to(store / "coreutils" / "bin" / "sleep")
            (Path(tmp) / "other").mkdir()
            (Path(tmp) / "other" / "sleep").symlink_to("/usr/bin/sleep")
            # A folder that the holder shows, with a sleep that links to a file that it does not show
            (Path(tmp) / "outside").mkdir()
            (Path(tmp) / "outside" / "sleep").write_text("")
            (Path(tmp) / "outside" / "sleep").chmod(0o755)
            (store / "leak" / "bin").mkdir(parents=True)
            (store / "leak" / "bin" / "sleep").symlink_to(Path(tmp) / "outside" / "sleep")
            # A folder named sleep is not a program
            (store / "dir" / "bin" / "sleep").mkdir(parents=True)
            # A chain of links that ends in the store but goes through a folder that the holder does not show
            (Path(tmp) / "hop").symlink_to(store / "coreutils" / "bin" / "coreutils")
            (store / "chain" / "bin").mkdir(parents=True)
            (store / "chain" / "bin" / "sleep").symlink_to(Path(tmp) / "hop")
            # A link whose path goes through a link to the store that the holder does not show
            (Path(tmp) / "via").symlink_to(store)
            (store / "via" / "bin").mkdir(parents=True)
            (store / "via" / "bin" / "sleep").symlink_to(Path(tmp) / "via" / "coreutils" / "bin" / "coreutils")
            # A chain inside the store, with a relative link and an absolute link
            (store / "good" / "bin").mkdir(parents=True)
            (store / "good" / "bin" / "sleep").symlink_to("../link")
            (store / "good" / "link").symlink_to(store / "coreutils" / "bin" / "sleep")

            def program(path: Path) -> None:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("")
                path.chmod(0o755)

            # The kernel resolves sub before "..", so x/bin/sleep runs out/real/sleep, outside the store
            program(Path(tmp) / "out" / "real" / "sleep")
            program(store / "x" / "real" / "sleep")
            (Path(tmp) / "out" / "a").mkdir()
            (store / "x" / "sub").symlink_to(Path(tmp) / "out" / "a")
            (store / "x" / "bin").mkdir()
            (store / "x" / "bin" / "sleep").symlink_to("../sub/../real/sleep")
            # An absolute link through out, which the holder does not show
            (store / "y" / "bin").mkdir(parents=True)
            (store / "y" / "bin" / "sleep").symlink_to(f"{tmp}/out/../store/x/real/sleep")
            # A link through a folder link in the store, and a relative link from the folder that it resolves to.
            # From the folder as written, ../prog is a link out of the store.
            program(store / "p" / "prog")
            (store / "p" / "q").mkdir()
            (store / "p" / "q" / "sleep").symlink_to("../prog")
            (store / "alias").symlink_to(store / "p" / "q")
            (store / "prog").symlink_to(Path(tmp) / "outside" / "sleep")
            (store / "rel" / "bin").mkdir(parents=True)
            (store / "rel" / "bin" / "sleep").symlink_to(store / "alias" / "sleep")
            # A link with ".." that stays in the store, as distribution packages make them
            program(store / "u" / "lib" / "core" / "sleep")
            (store / "u" / "bin").mkdir(parents=True)
            (store / "u" / "bin" / "sleep").symlink_to("../lib/core/sleep")
            # An entry of HOLDER_PATHS that is a link to a folder outside them
            program(Path(tmp) / "realstore" / "c" / "bin" / "sleep")
            (Path(tmp) / "linkstore").symlink_to(Path(tmp) / "realstore")
            with mock.patch.object(np, "HOLDER_PATHS", [str(store)]):
                # home-bin and other are not in the holder, the sleep of leak, chain and via links out of it, and
                # dir/bin/sleep is a folder. So sw counts.
                folders = ["relative", f"{tmp}/home-bin", f"{store}/leak/bin", f"{store}/dir/bin", f"{store}/chain/bin",
                           f"{store}/via/bin", f"{tmp}/other", f"{tmp}/sw"]
                found = np.holder_sleep(":".join(folders))
                self.assertEqual(found, str(store / "coreutils" / "bin" / "sleep"))
                for name in ("good", "rel", "u"):
                    self.assertEqual(np.holder_sleep(f"{store}/{name}/bin"), str(store / name / "bin" / "sleep"))
                for path in (f"{tmp}/home-bin", f"{store}/leak/bin", f"{store}/dir/bin", f"{store}/chain/bin",
                             f"{store}/via/bin", f"{store}/x/bin", f"{store}/y/bin"):
                    with self.assertRaises(np.HarnessError):
                        np.holder_sleep(path)
            with mock.patch.object(np, "HOLDER_PATHS", [f"{tmp}/linkstore"]):
                for path in (f"{tmp}/linkstore/c/bin", f"{tmp}/realstore/c/bin"):
                    with self.assertRaises(np.HarnessError):
                        np.holder_sleep(path)
            # An entry that is a link is the same link in the holder, so the walk follows its text. A link to the
            # store counts, and a link through a folder outside the holder does not.
            (Path(tmp) / "storelink").symlink_to(store)
            (store / "sl" / "bin").mkdir(parents=True)
            (store / "sl" / "bin" / "sleep").symlink_to(f"{tmp}/storelink/coreutils/bin/coreutils")
            (Path(tmp) / "hop-dir").symlink_to(store)
            (Path(tmp) / "hoplink").symlink_to(Path(tmp) / "hop-dir")
            (store / "hl" / "bin").mkdir(parents=True)
            (store / "hl" / "bin" / "sleep").symlink_to(f"{tmp}/hoplink/coreutils/bin/coreutils")
            with mock.patch.object(np, "HOLDER_PATHS", [str(store), f"{tmp}/storelink", f"{tmp}/hoplink"]):
                self.assertEqual(np.holder_sleep(f"{store}/sl/bin"), str(store / "sl" / "bin" / "sleep"))
                with self.assertRaises(np.HarnessError):
                    np.holder_sleep(f"{store}/hl/bin")
            # The kernel follows at most 40 links, and an entry link counts. c0/sleep uses 2 links (itself and
            # storelink), and each later c<k>/sleep links to c<k-1>/sleep.
            (store / "c0").mkdir()
            (store / "c0" / "sleep").symlink_to(f"{tmp}/storelink/coreutils/bin/coreutils")
            for k in range(1, 40):
                (store / f"c{k}").mkdir()
                (store / f"c{k}" / "sleep").symlink_to(store / f"c{k - 1}" / "sleep")
            entries = [str(store), f"{tmp}/storelink"]
            self.assertEqual(np._holder_path(str(store / "c38"), "sleep", entries, [40]),
                             str(store / "coreutils" / "bin" / "coreutils"))  # 40 links
            self.assertIsNone(np._holder_path(str(store / "c39"), "sleep", entries, [40]))  # 41 links
            # bwrap makes the folders above the entries that the host has only. With no gone/store on the host,
            # gone is not in the holder, and a link through gone/.. fails there.
            (Path(tmp) / "gone").mkdir()
            (store / "gn" / "bin").mkdir(parents=True)
            (store / "gn" / "bin" / "sleep").symlink_to(f"{tmp}/gone/../store/coreutils/bin/coreutils")
            with mock.patch.object(np, "HOLDER_PATHS", [str(store), f"{tmp}/gone/store"]):
                with self.assertRaises(np.HarnessError):
                    np.holder_sleep(f"{store}/gn/bin")
            # bwrap makes the folders above an entry, so a host link there (/nix -> /opt/nixroot) does not count
            program(Path(tmp) / "nixroot" / "store" / "x" / "bin" / "sleep")
            (Path(tmp) / "nixlink").symlink_to(Path(tmp) / "nixroot")
            with mock.patch.object(np, "HOLDER_PATHS", [f"{tmp}/nixlink/store"]):
                self.assertEqual(np.holder_sleep(f"{tmp}/nixlink/store/x/bin"), f"{tmp}/nixlink/store/x/bin/sleep")
            # The kernel refuses a part after a file or a missing folder, and a final "/" or "." after a file
            for target in ("coreutils/bin/coreutils/x", "coreutils/bin/coreutils/..", "missing/../coreutils",
                           "coreutils/bin/coreutils/", "coreutils/bin/coreutils/."):
                self.assertIsNone(np._holder_path(str(store), target, [str(store)], [40]), target)
            self.assertEqual(np._holder_path(str(store), "coreutils/bin/../bin/", [str(store)], [40]),
                             str(store / "coreutils" / "bin"))
            # A loop of links ends the walk
            (store / "loop-a").symlink_to(store / "loop-b")
            (store / "loop-b").symlink_to(store / "loop-a")
            self.assertIsNone(np._holder_path(str(store), "loop-a/sleep", [str(store)], [40]))
            # On this host, a sleep link outside the holder does not count, and the result is below HOLDER_PATHS
            found = np.holder_sleep(f"{tmp}/home-bin:" + os.environ.get("PATH", ""))
            # The walk keeps the entries as written (a host link above them, such as /nix, stays), and the program
            # resolves below the target of one
            roots = [os.path.normpath(p) for p in np.HOLDER_PATHS]
            self.assertTrue(any(np._below(os.path.dirname(found), root) for root in roots), found)
            real_roots = [os.path.realpath(p) for p in np.HOLDER_PATHS]
            self.assertTrue(any(np._below(os.path.realpath(found), root) for root in real_roots), found)

    def test_holder_stop_is_short(self) -> None:
        """PID 1 of a namespace ignores SIGTERM from outside it. start_session_namespaces after a failed start,
        stop_started and stop_state_processes each send SIGKILL to the holder after HOLDER_STOP_WAIT. Each stop
        ends in less than 2 s, and the default wait of 3 s does not."""
        code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"

        def stops_in_time(stop: Any) -> None:
            proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True)
            try:
                proc.stdout.readline()  # it ignores SIGTERM from here on
                began = time.monotonic()
                stop(proc)
                self.assertLess(time.monotonic() - began, 2.0)
                self.assertIsNotNone(proc.poll())
            finally:
                proc.kill()
                proc.wait()
                proc.stdout.close()

        def failed_start(proc: subprocess.Popen[Any]) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                state = {"session_dir": tmp, "identity": {"user": "demo", "host": "stage", "bwrap": "/usr/bin/bwrap",
                                                          "suite_root": tmp, "account_words": []}}
                with mock.patch.object(np.subprocess, "Popen", return_value=proc), \
                        mock.patch.object(np, "_children", return_value=[]):
                    with self.assertRaises(np.HarnessError):
                        np.start_session_namespaces(state, timeout=0.1)

        def record(proc: subprocess.Popen[Any]) -> dict[str, Any]:
            return np.record_process(proc, name="sandbox", cmd=["x"], group=True)

        stops_in_time(failed_start)
        stops_in_time(lambda proc: np.stop_started([(record(proc), proc)]))
        stops_in_time(lambda proc: np.stop_state_processes({"processes": {"sandbox": record(proc)}}))

    def test_join_refuses_a_stopped_holder(self) -> None:
        """A PID whose start time does not match is not the holder any more, so nothing joins it. A join that
        fails closes every descriptor that it opened."""
        start = np.proc_start_time(os.getpid())
        seen: list[tuple[list[str], dict[int, tuple[str, bool]]]] = []

        def fake_execv(path: str, args: list[str]) -> None:
            # Record what bwrap would get: the arguments, and the target of each descriptor below 10
            held = {}
            for fd in range(3, 10):
                try:
                    held[fd] = (os.readlink(f"/proc/self/fd/{fd}"), os.get_inheritable(fd))
                except OSError:
                    pass
            seen.append((list(args), held))

        def join(argv: list[str]) -> int:
            before = sorted(os.listdir("/proc/self/fd"))
            with mock.patch.object(np.os, "execv", side_effect=fake_execv):
                result = np.join_session_namespaces(argv)
            self.assertEqual(sorted(os.listdir("/proc/self/fd")), before, argv)  # nothing stays open
            return result

        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(join([str(os.getpid()), str(start + 1), "/usr/bin/bwrap"]), 1)
            self.assertEqual(join(["999999999", "1", "/usr/bin/bwrap"]), 1)
            self.assertEqual(join(["x"]), 1)
            self.assertEqual(join([str(os.getpid()), str(start)]), 1)  # no command
            # The holder ends between the two opens
            real_open = os.open
            calls: list[str] = []

            def second_open_fails(path: str, flags: int) -> int:
                calls.append(path)
                if len(calls) == 2:
                    raise FileNotFoundError(path)
                return real_open(path, flags)

            with mock.patch.object(np.os, "open", side_effect=second_open_fails):
                self.assertEqual(join([str(os.getpid()), str(start), "/usr/bin/bwrap"]), 1)
            self.assertEqual(len(calls), 2)
            # No free descriptor below 10
            with mock.patch.object(np.os, "fstat"):
                self.assertEqual(join([str(os.getpid()), str(start), "/usr/bin/bwrap"]), 1)
            self.assertEqual(seen, [])
        self.assertIn("Start the session again", err.getvalue())
        self.assertIn("no free file descriptor below 10", err.getvalue())
        self.assertIn("needs PID START COMMAND", err.getvalue())

        user, pid = os.readlink("/proc/self/ns/user"), os.readlink("/proc/self/ns/pid")
        join([str(os.getpid()), str(start), "/usr/bin/bwrap", "--userns", "{userns}", "--pidns", "{pidns}", "--",
              "true"])
        args, held = seen.pop()
        self.assertEqual([args[0], args[1], args[3], args[5:]], ["/usr/bin/bwrap", "--userns", "--pidns", ["--", "true"]])
        fds = (int(args[2]), int(args[4]))
        self.assertTrue(all(3 <= fd < 10 for fd in fds), fds)  # a shell can close only these
        self.assertEqual([held.get(fd) for fd in fds], [(user, True), (pid, True)])
        # The closer gets the same numbers, in order. A user argument that holds a placeholder, or that is
        # exactly a placeholder or the closer, stays the same.
        join([str(os.getpid()), str(start), "/usr/bin/bwrap", "--userns", "{userns}", "--pidns", "{pidns}", "--",
              "/bin/sh", "-c", np.CLOSER_SCRIPT, "sh",
              "echo", 'x "${pidns}" {userns}', "{pidns}", "{userns}", np.CLOSER_SCRIPT])
        args, held = seen.pop()
        script = args[args.index("-c") + 1]
        numbers = [int(w.split("<")[0]) for w in script.split()[1:3]]
        self.assertEqual(numbers, [int(args[2]), int(args[4])])
        self.assertEqual([held.get(n) for n in numbers], [(user, True), (pid, True)])
        self.assertEqual(args[-4:], ['x "${pidns}" {userns}', "{pidns}", "{userns}", np.CLOSER_SCRIPT])
        # A bwrap that is gone is an error, and the copies are closed again
        before = sorted(os.listdir("/proc/self/fd"))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(np.join_session_namespaces([str(os.getpid()), str(start), "/nonexistent/bwrap", "--userns",
                                                         "{userns}", "--pidns", "{pidns}", "--", "true"]), 1)
        self.assertIn("cannot run /nonexistent/bwrap", err.getvalue())
        self.assertEqual(sorted(os.listdir("/proc/self/fd")), before)

    def test_sandbox_bind_option(self) -> None:
        ctx = np.RepoContext(workspace_dir=Path("/w/workspace"), suite_root=Path("/w"), change_set=None)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve() / "vk"
            folder.mkdir()
            link = Path(tmp).resolve() / "vk-link"
            link.symlink_to(folder)
            args = argparse.Namespace(demo_identity="demo@stage", tz=None, sandbox_bind=[str(link)])
            with mock.patch.object(np, "usable_bwrap", return_value="/usr/bin/bwrap"):
                identity, _tz = np._identity_options(args, ctx)
                self.assertEqual(identity["binds"], [str(folder)])  # the mount table shows the target
                (folder / "file").write_text("")
                for bad, why in (("/home", "cannot show"), ("/opt", "cannot show"), ("/", "cannot show"),
                                 ("/etc", "cannot show"), (str(Path(tmp) / "missing"), "is not a folder"),
                                 (str(folder / "file"), "is not a folder")):
                    with self.assertRaises(np.HarnessError) as caught:
                        np._identity_options(argparse.Namespace(demo_identity="demo@stage", tz=None, sandbox_bind=[bad]), ctx)
                    self.assertIn(why, str(caught.exception))
                # A folder that holds the session directory would cover its bind
                with self.assertRaises(np.HarnessError):
                    np._identity_options(args, ctx, link / "session")
                np._identity_options(args, ctx, Path(tmp) / "elsewhere")
            with self.assertRaises(np.HarnessError):
                np._identity_options(argparse.Namespace(demo_identity=None, tz=None, sandbox_bind=[str(folder)]), ctx)
            state = {"session_dir": str(Path(tmp) / "s"), "identity": {**identity, "account_words": ["someone"]}}
            cmd = np.wrap_identity(state, ["/usr/bin/true"])
            at = cmd.index(str(folder))
            self.assertEqual(cmd[at - 1 : at + 2], ["--bind", str(folder), str(folder)])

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
            targets = [cmd[k + 2] for k, a in enumerate(cmd[: cmd.index("--")]) if a in ("--bind", "--ro-bind", "--symlink")]
            for absent in ("/home", "/opt", "/media", "/mnt", "/run/media", "/run/dbus", "/srv", "/var"):
                self.assertNotIn(absent, targets)
            self.assertIn(("--tmpfs", "/var"), pairs)
            # Every process of the session shares one /tmp, a folder of the session.
            self.assertEqual(cmd[cmd.index("/tmp") - 2 : cmd.index("/tmp")], ["--bind", str(session_dir / "tmp")])
            self.assertNotIn("/media", [cmd[k + 1] for k, a in enumerate(cmd) if a == "--bind"])
            self.assertNotIn("/run/user", cmd[: cmd.index("--")])  # host mounts below it stay out
            self.assertIn(("--dev", "/dev"), pairs)
            self.assertNotIn(("--dev-bind", "/dev"), pairs)
            # The session directory is writable even inside the read-only suite checkout: its bind comes later.
            self.assertGreater(cmd.index(str(session_dir)), cmd.index(str(suite.resolve())))
            self.assertEqual(cmd[cmd.index(str(session_dir)) - 1], "--bind")
            self.assertEqual(cmd[-3:], ["/opt/phosphor-works/workspace/build-lambent/bin/lambent", "--flag",
                                        "/opt/phosphor-works/data"])
            ro = cmd.index("/opt/phosphor-works") - 2
            self.assertEqual(cmd[ro : ro + 3], ["--ro-bind", str(suite.resolve()), "/opt/phosphor-works"])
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
            # The folder of another binary outside the suite shows too, but not one that names the account.
            ctl = write_executable(root / "ctl-build" / "bin" / "lambentctl", "#!/bin/sh\n")
            named = write_executable(root / "home" / "someone" / "bin" / "lambentctl", "#!/bin/sh\n")
            for tool, shown in ((ctl, True), (named, False)):
                other_cmd, _ = np.prepare_launch({**state, "binaries": {"lambentctl": str(tool)}}, [str(lambent)], env)
                binds = [other_cmd[k + 1] for k, a in enumerate(other_cmd) if a == "--bind"]
                self.assertEqual(str(tool.parent.resolve()) in binds, shown, tool)
            # The launcher of the compositor starts the session's lambentctl at its place in the sandbox.
            suite_ctl = write_elf(build / "bin" / "lambentctl", ["libPhosphorIpc.so"], f"{libs.resolve()}/ipc")
            np.write_lambentctl_launcher({**state, "binaries": {"lambentctl": str(suite_ctl)}})
            self.assertEqual((session_dir / "runtime" / "bin" / "lambentctl").read_text().splitlines(), [
                "#!/bin/sh",
                "export LD_LIBRARY_PATH=/opt/phosphor-works/workspace/build-lambent/_deps/phosphor-libs-build/libs/ipc:"
                '/opt/phosphor-works/workspace/build-lambent/_deps/phosphor-libs-build/libs/deep"${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"',
                'exec /opt/phosphor-works/workspace/build-lambent/bin/lambentctl "$@"',
            ])
            # A lambentctl that the sandbox must not show gives a warning and no launcher, and no error.
            with contextlib.redirect_stderr(io.StringIO()) as err:
                np.write_lambentctl_launcher({**state, "binaries": {"lambentctl": str(named)}})
            self.assertIn("the sandbox cannot show", err.getvalue())
            self.assertFalse((session_dir / "runtime" / "bin" / "lambentctl").exists())
            self.assertNotIn("MAIL", out)
            self.assertEqual(out["DBUS_SYSTEM_BUS_ADDRESS"], "unix:path=/run/someone/bus")
            del out["DBUS_SYSTEM_BUS_ADDRESS"]
            # Outside the bwrap arguments (which bind the real checkout), nothing names the account.
            self.assertNotIn("someone", " ".join(cmd[cmd.index("--") :]) + " ".join(out.values()))
            self.assertEqual(text.count("someone"), 2)  # the source of the read-only bind, and the bus above
            # With the host system bus, the sandbox shows the host's /run/dbus.
            host_cmd, _ = np.prepare_launch({**state, "system_bus": "host"}, [str(lambent)], {})
            if os.path.isdir("/run/dbus"):
                self.assertIn(("--bind", "/run/dbus"), list(zip(host_cmd, host_cmd[1:])))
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
            print(json.dumps({"program": os.path.realpath(sys.argv[0]), "argv": sys.argv[1:],
                              "socket": os.environ.get("LAMBENT_SOCKET", "")}))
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
    def test_start_stops_what_a_stale_session_left(self) -> None:
        """A session whose compositor stopped can leave its buses and its sandbox holder running. start stops them
        (holder last) before it resets the session directory."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mocks = write_mocks(root / "bins")
            session_dir = root / "sessions" / "stale"
            session_dir.mkdir(parents=True)
            left = [subprocess.Popen(["sleep", "300"], start_new_session=True) for _ in range(2)]
            try:
                records = [np.record_process(p, name=n, cmd=["sleep"], group=True) for p, n in zip(left, ("dbus", "sandbox"))]
                stopped: list[str] = []
                state = {"processes": {"compositor": None, "dbus": records[0], "sandbox": records[1], "apps": []}}
                with mock.patch.object(np, "stop_recorded_process", side_effect=lambda e, **_: stopped.append(e["name"])):
                    np.stop_state_processes(state)
                self.assertEqual(stopped, ["dbus", "sandbox"])
                (session_dir / "state.json").write_text(json.dumps({"version": 2, **state}), encoding="utf-8")
                where = ["--session", "stale", "--dir", str(session_dir)]
                base = [sys.executable, str(TOOL_PATH)]
                start = subprocess.run([*base, "start", *where, "--phosphor-bin", str(mocks["phosphor"])],
                                       capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(start.returncode, 0, start.stderr)
                subprocess.run([*base, "stop", *where], capture_output=True, timeout=30, check=False)
                for proc in left:
                    self.assertIsNotNone(proc.wait(timeout=5))
            finally:
                for proc in left:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()

    def test_start_refuses_a_bus_outside_the_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mocks = write_mocks(root / "bins")
            session_dir = root / "s1"
            # A dbus-daemon that gives the address of another bus.
            daemon = root / "path" / "dbus-daemon"
            daemon.parent.mkdir()
            daemon.write_text(
                "#!/bin/sh\n"
                'for a; do case $a in --print-address=*) echo "unix:path=/nonexistent/host/bus" >&"${a#*=}";; esac; done\n'
                "exec sleep 300\n",
                encoding="utf-8",
            )
            daemon.chmod(0o755)
            env = {"PATH": f"{daemon.parent}:{os.environ['PATH']}"}
            argv = ["start", "--session", "s1", "--dir", str(session_dir), "--phosphor-bin", str(mocks["phosphor"])]
            started: list[dict[str, Any]] = []
            record = np.record_process

            def keep_record(*args: Any, **kwargs: Any) -> dict[str, Any]:
                started.append(record(*args, **kwargs))
                return started[-1]

            # With the fault present, start leaves its processes, and the state file goes with the directory.
            self.addCleanup(lambda: [np.stop_recorded_process(entry) for entry in started])
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(np, "record_process", side_effect=keep_record),
                mock.patch.object(np, "_sweep_dbus_activated") as sweep,
                mock.patch.object(np, "stop_recorded_process", side_effect=np.stop_recorded_process) as stop,
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                code = np.main(argv)
            self.assertNotEqual(code, 0)
            self.assertIn("not the private bus of the session", err.getvalue())
            sweep.assert_not_called()
            self.assertEqual([call.args[0]["name"] for call in stop.call_args_list], ["dbus"])
            self.assertFalse((session_dir / "runtime" / "phosphor.args.json").exists())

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
                # Phosphor publishes the placement API, on the bus of the session and never on the host's.
                self.assertIn("--session-bus", comp_args)
                self.assertNotEqual(comp_env["DBUS_SESSION_BUS_ADDRESS"], env["DBUS_SESSION_BUS_ADDRESS"])
                self.assertEqual(comp_env["DBUS_SESSION_BUS_ADDRESS"], state["dbus_address"])
                self.assertEqual(comp_env["PHOSPHOR_PRIVATE_SESSION_BUS"], state["dbus_address"])
                self.assertIn(f"unix:path={session_dir}/runtime/", comp_env["DBUS_SESSION_BUS_ADDRESS"])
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
                # A program that does not exist is an error of run, not only of the log
                missing = subprocess.run(
                    [sys.executable, str(TOOL_PATH), "run", "--session", "test1", "--dir", str(session_dir), "--bg",
                     "--", "no-such-program"], env=env, capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual((missing.returncode, missing.stdout), (1, ""), missing.stderr)
                self.assertIn("no such program", missing.stderr)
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
                    self.assert_lock_command_reaches(comp_env, first, state)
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
                        # The compositor still runs with its first PATH, and finds the new build.
                        self.assert_lock_command_reaches(comp_env, other, state)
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

    def assert_lock_command_reaches(self, comp_env: dict[str, str], build: Path, state: dict) -> None:
        """The compositor starts its lock command (lambentctl) by name. That is the one in build, and it calls the
        shell of the session."""
        ran = subprocess.run(["/bin/sh", "-c", "lambentctl call lock.lock"], env=comp_env, capture_output=True,
                             text=True, timeout=30, check=True)
        answer = json.loads(ran.stdout)
        self.assertEqual(answer["program"], str((build / "lambentctl").resolve()))
        self.assertEqual(answer["argv"], ["call", "lock.lock"])
        self.assertEqual(answer["socket"], state["lambent_socket"])

    def test_the_compositor_finds_the_lambentctl_of_a_later_shell(self) -> None:
        """start knows no Lambent, then shell brings one. A start in the same directory has no launcher of the
        earlier session."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mocks = write_mocks(root / "bins")
            session_dir = root / "sessions" / "later"
            base = [sys.executable, str(TOOL_PATH)]
            where = ["--session", "later", "--dir", str(session_dir)]
            start_cmd = [*base, "start", *where, "--phosphor-bin", str(mocks["phosphor"]), "--json"]
            launcher = session_dir / "runtime" / "bin" / "lambentctl"
            # --dir can name a folder with a bin of the user, which start leaves alone.
            kept = write_executable(session_dir / "bin" / "tool", "#!/bin/sh\n")
            try:
                start = subprocess.run(start_cmd, capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(start.returncode, 0, start.stderr)
                self.assertFalse(launcher.exists())
                comp_env = json.loads((session_dir / "runtime" / "phosphor.env.json").read_text())
                subprocess.run([*base, "shell", *where, "--lambent-bin", str(mocks["lambent"])],
                               capture_output=True, text=True, timeout=30, check=True)
                self.assert_lock_command_reaches(comp_env, root / "bins", json.loads(start.stdout))
                subprocess.run([*base, "stop", *where], capture_output=True, timeout=30, check=True)
                start = subprocess.run(start_cmd, capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(start.returncode, 0, start.stderr)
                self.assertFalse(launcher.exists())
                self.assertTrue(kept.is_file())
            finally:
                subprocess.run([*base, "stop", *where], capture_output=True, timeout=30, check=False)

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
            self.assertIn("does not name the host account or machine", named.stderr)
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
                launcher = str(session_dir / "runtime" / "bin" / "lambentctl")
                locked = subprocess.run([*base, "run", *where, "--", launcher, "x"],
                                        capture_output=True, text=True, timeout=30, check=True)
                self.assertEqual(json.loads(locked.stdout)["program"], str(mocks["lambentctl"].resolve()))
                # No device that leads to a real light shows, and /sys is read-only. ls and test open no device.
                lights = subprocess.run([*base, "run", *where, "--", "sh", "-c", LIGHTS_PROBE],
                                        capture_output=True, text=True, timeout=30, check=True)
                self.assertEqual(lights.stdout, "null\n")
                # The processes of the session share one /tmp, and /run/dbus hides the host system bus.
                subprocess.run([*base, "run", *where, "--", "sh", "-c", "echo shared > /tmp/np-shared"],
                               capture_output=True, text=True, timeout=30, check=True)
                shared = subprocess.run(
                    [*base, "run", *where, "--", "sh", "-c",
                     "cat /tmp/np-shared; ls -A /opt /var; for p in /run/dbus /media /mnt /srv /run/media; do "
                     "test -e $p && echo $p; done; true"],
                    capture_output=True, text=True, timeout=30, check=True,
                )
                var = ["cache"] * os.path.isdir("/var/cache/fontconfig") + ["lib", "lock", "run", "tmp"]
                self.assertEqual(shared.stdout.split(), ["shared", "/opt:", "phosphor-works", "/var:", *var])
                # The account and the host name show in no variable, and in no mount but the suite checkout's.
                account = np.host_identity_words(dict(os.environ))
                inside = subprocess.run(
                    [*base, "run", *where, "--", "sh", "-c",
                     "env; echo ===; cat /proc/self/mountinfo; echo ===; "
                     "for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline; echo; done; echo ===; "
                     "for p in /proc/[0-9]*; do tr '\\0' '\\n' < $p/environ; done; "
                     "cat /proc/1/root/etc/passwd /proc/1/root/etc/hostname 2>/dev/null; ls /proc/1/root; "
                     "echo ===; for f in /proc/[0-9]*/fd/*; do readlink $f; done 2>/dev/null"],
                    capture_output=True, text=True, timeout=30, check=True,
                ).stdout
                env_text, mountinfo, processes, holder, fds = inside.split("===\n")
                # No session program holds a descriptor of the session's namespaces (the closer closed them)
                self.assertFalse([f for f in fds.split() if f.startswith(("user:[", "pid:["))], fds)
                self.assertIn("/dev/null", fds.split())
                self.assertFalse([w for w in account if w in env_text], env_text)
                # The bind mount of the suite checkout at /opt/phosphor-works is the one line that names it.
                named = [ln for ln in mountinfo.splitlines() if any(w in ln for w in account)]
                self.assertTrue(all(ln.split()[4] == "/opt/phosphor-works" for ln in named), named)
                # No host folder shows but the allowlist, the suite checkout and the folders of the session.
                resolv = os.path.realpath("/etc/resolv.conf")  # a file in /run shows alone, else its folder
                dns = [resolv if os.path.dirname(resolv) == "/run" else os.path.dirname(resolv)]
                allowed = [*np.SANDBOX_SYSTEM_PATHS, "/dev", "/proc", "/tmp", "/var", "/opt/phosphor-works",
                           "/home/demo", "/etc", str(session_dir), *(dns * np._below(resolv, "/run"))]
                points = [ln.split()[4] for ln in mountinfo.splitlines()]
                self.assertIn("/", points)
                self.assertEqual([p for p in points if p != "/" and not any(np._below(p, a) for a in allowed)], [],
                                 mountinfo)
                # /proc shows only the processes of the session, none with the account or the real checkout path
                lines = [ln for ln in processes.splitlines() if ln.strip()]
                self.assertLess(len(lines), 30, processes)
                # The buses run in the session's PID namespace too, so the process IDs they give mean the same
                self.assertEqual(len([ln for ln in lines if ln.startswith(shutil.which("dbus-daemon") or "-")]), 2, lines)
                # A NixOS store path can hold the host name in the system's name, so the test skips those.
                suite_root = str(np.detect_repo_context().suite_root.resolve())
                plain = [re.sub(r"/nix/store/\S*", "", ln) for ln in lines]
                self.assertFalse([ln for ln in plain if np.text_names_account(ln, account) or suite_root in ln], lines)
                # Every process can read the environment and root folder of the others, the holder's too
                # (PID 1). They hold no account or host name, and the holder has no /etc.
                plain = [re.sub(r"/nix/store/\S*", "", ln) for ln in holder.splitlines()]
                self.assertFalse([ln for ln in plain if np.text_names_account(ln, account) or suite_root in ln], holder)
                self.assertNotIn("etc", holder.split())
                # The session's /tmp is a folder of the session directory, and the root field of its line shows it.
                tmp_line = next(ln.split() for ln in mountinfo.splitlines() if ln.split()[4] == "/tmp")
                self.assertTrue(tmp_line[3].endswith("/sessions/id1/tmp"), tmp_line)
                shell_env = json.loads((session_dir / "runtime" / "lambent.env.json").read_text(encoding="utf-8"))
                self.assertEqual((shell_env["USER"], shell_env["HOME"]), ("demo", "/home/demo"))
                # No variable names the host user or HOME (the session paths may hold the host name by chance).
                self.assertFalse([k for k, v in shell_env.items() if np.text_names_account(v, account)])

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
            procs = state["processes"]
            records = (procs["compositor"], procs["shell"], app, procs["dbus"], procs["system_dbus"], procs["sandbox"])
            alive = [rec for rec in records if np.record_alive(rec) or np.group_pids(rec["pid"])]
            for rec in alive:  # the test stops what stop left, before it fails
                np.stop_recorded_process({**rec, "group": True}, timeout=0.2)
            self.assertEqual([rec["name"] for rec in alive], [])


class NestedPhosphorFullDETests(unittest.TestCase):
    def test_full_de_suite_app_layouts_and_afterglow_ctl(self) -> None:
        """mullion, lanthorn, and aglow-mux resolve across standalone and superbuild layouts. ctl supports afterglow."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set=None)

            self.assertIn("mullion", np.SUITE_NAMES)
            self.assertIn("lanthorn", np.SUITE_NAMES)

            # Mullion standalone layout (mullion/mullion) vs superbuild (bin/mullion).
            mul_old = write_executable(root / "Mullion" / "build" / "mullion" / "mullion", "#!/bin/sh\n")
            mul_new = write_executable(root / "workspace" / "build" / "bin" / "mullion", "#!/bin/sh\n")
            os.utime(mul_old, (mul_new.stat().st_mtime - 100, mul_new.stat().st_mtime - 100))
            self.assertEqual(np.choose_suite_binary("mullion", ctx).path, mul_new.resolve())

            # Lanthorn standalone layout (lanthorn/lanthorn).
            lan = write_executable(root / "Lanthorn" / "build" / "lanthorn" / "lanthorn", "#!/bin/sh\n")
            self.assertEqual(np.choose_suite_binary("lanthorn", ctx).path, lan.resolve())

            # Afterglow without aglow-mux still counts (safe for aglow-only builds), and aglow-mux resolves beside it.
            ag = write_executable(root / "Afterglow" / "build" / "afterglow" / "afterglow", "#!/bin/sh\n")
            write_executable(root / "Afterglow" / "build" / "afterglow" / "aglow", "#!/bin/sh\n")
            ag_choice = np.choose_suite_binary("afterglow", ctx)
            self.assertEqual(ag_choice.path, ag.resolve())
            mux = write_executable(root / "Afterglow" / "build" / "afterglow" / "aglow-mux", "#!/bin/sh\n")
            self.assertEqual(np.choose_suite_binary("aglow-mux", ctx).path, mux.resolve())
            self.assertEqual(np.companion_binary("aglow-mux", ag_choice, ctx).path, mux.resolve())

            # ctl afterglow runs '<afterglow> ctl ...' inside the session client environment.
            mock_ag = write_executable(
                root / "bins" / "afterglow",
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "print(json.dumps({'argv': sys.argv[1:], 'wl': os.environ.get('WAYLAND_DISPLAY', ''), "
                "'desktop': os.environ.get('XDG_CURRENT_DESKTOP', '')}))\n",
            )
            session_dir = root / "session"
            session_dir.mkdir()
            state = {
                "session": "ctl-ag",
                "session_dir": str(session_dir),
                "wayland_display": "wayland-42",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "dbus_address": "unix:path=/tmp/fake-bus",
                "binaries": {"afterglow": str(mock_ag)},
            }
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch.object(np.subprocess, "run", wraps=subprocess.run) as run_spy:
                code = np._run_ctl(state, ctx, "afterglow", ["ls", "--json"], replace=("foo", "bar"))
            self.assertEqual(code, 0)
            self.assertEqual(run_spy.call_args[0][0], [str(mock_ag), "ctl", "ls", "--json"])
            ctl_payload = json.loads(out.getvalue())
            self.assertEqual(ctl_payload["argv"], ["ctl", "ls", "--json"])
            self.assertEqual(ctl_payload["wl"], "wayland-42")
            self.assertEqual(ctl_payload["desktop"], "Phosphor")
            with self.assertRaises(np.HarnessError):
                np._run_ctl(state, ctx, "unknown", [])

    def test_write_suite_launchers_and_sandbox_translation(self) -> None:
        """write_suite_launchers creates wrappers for all discovered suite tools, including sandbox translation."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "home" / "someone" / "pw"
            wt_facet = write_executable(suite / ".worktrees" / "s1" / "Facet" / "build" / "bin" / "facet", "#!/bin/sh\n")
            (suite / ".worktrees" / "s1" / "Facet" / "build" / "plugins").mkdir()
            (suite / ".worktrees" / "s1" / "Facet" / "build" / "qml_install").mkdir()
            write_executable(suite / "Facet" / "build" / "bin" / "facet", "#!/bin/sh\n")

            sb = suite / "workspace" / "build"
            libs = sb / "libs"
            mullion = write_elf(sb / "bin" / "mullion", ["libMul.so"], str(libs))
            write_elf(libs / "libMul.so", [], "")
            (sb / "plugins").mkdir()
            (sb / "qml_install").mkdir()
            afterglow = write_executable(sb / "afterglow" / "afterglow", "#!/bin/sh\n")
            aglow = write_executable(sb / "afterglow" / "aglow", "#!/bin/sh\n")
            aglow_mux = write_executable(sb / "afterglow" / "aglow-mux", "#!/bin/sh\n")
            lumen = write_executable(sb / "bin" / "lumen", "#!/bin/sh\n")
            lanthorn = write_executable(sb / "bin" / "lanthorn", "#!/bin/sh\n")
            phosphorctl = write_executable(sb / "bin" / "phosphorctl", "#!/bin/sh\n")
            lambentctl = write_executable(sb / "bin" / "lambentctl", "#!/bin/sh\n")
            write_executable(sb / "bin" / "lambent", "#!/bin/sh\n")

            ctx = np.RepoContext(workspace_dir=suite / "workspace", suite_root=suite, change_set="s1")
            discovered = np.discover_suite_binaries(
                ctx, existing={"phosphorctl": str(phosphorctl)}, include_lambent=False
            )
            # Change-set Facet beats main Facet. lambentctl is omitted when include_lambent=False.
            self.assertEqual(discovered["facet"], str(wt_facet.resolve()))
            self.assertEqual(discovered["mullion"], str(mullion.resolve()))
            self.assertEqual(discovered["afterglow"], str(afterglow.resolve()))
            self.assertEqual(discovered["aglow"], str(aglow.resolve()))
            self.assertEqual(discovered["aglow-mux"], str(aglow_mux.resolve()))
            self.assertEqual(discovered["lumen"], str(lumen.resolve()))
            self.assertEqual(discovered["lanthorn"], str(lanthorn.resolve()))
            self.assertEqual(discovered["phosphorctl"], str(phosphorctl))
            self.assertNotIn("lambentctl", discovered)

            # With include_lambent=True, lambentctl is included too.
            with_lambent = np.discover_suite_binaries(
                ctx, existing={"phosphorctl": str(phosphorctl), "lambentctl": str(lambentctl)}, include_lambent=True
            )
            self.assertEqual(with_lambent["lambentctl"], str(lambentctl))

            # Non-sandboxed launchers include QT_PLUGIN_PATH and QML_IMPORT_PATH when present near the binary.
            session_dir = root / "run" / "s1"
            state: dict[str, Any] = {
                "session": "s1",
                "session_dir": str(session_dir),
                "wayland_display": "wayland-1",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "dbus_address": "unix:path=/tmp/fake-bus",
                "binaries": {"phosphorctl": str(phosphorctl)},
                "suite_binaries": discovered,
            }
            written = np.write_suite_launchers(state)
            self.assertIn("facet", written)
            self.assertIn("mullion", written)
            self.assertIn("aglow-mux", written)
            self.assertIn("lanthorn", written)
            facet_wrapper = (session_dir / "runtime" / "bin" / "facet").read_text(encoding="utf-8")
            self.assertIn("export QT_PLUGIN_PATH=", facet_wrapper)
            self.assertIn("export QML_IMPORT_PATH=", facet_wrapper)
            self.assertIn(f'exec {wt_facet.resolve()} "$@"', facet_wrapper)

            # runtime/bin is prepended to PATH in build_client_env and write_env_file.
            client_env = np.build_client_env(state)
            self.assertEqual(client_env["PATH"].split(":")[0], str(session_dir / "runtime" / "bin"))
            env_sh = np.write_env_file(session_dir, state, {"HOME": "/home/real", "XDG_DATA_DIRS": "/usr/share"}).read_text()
            self.assertIn(f"export PATH={session_dir / 'runtime' / 'bin'}", env_sh)

            # Under --demo-identity sandbox, paths inside suite_root translate to /opt/phosphor-works.
            sandbox_state = {
                **state,
                "identity": {
                    "user": "demo",
                    "host": "stage",
                    "bwrap": "/usr/bin/bwrap",
                    "suite_root": str(suite.resolve()),
                    "account_words": ["someone", str(root / "home" / "someone")],
                },
            }
            np.write_suite_launchers(sandbox_state)
            mul_wrapper = (session_dir / "runtime" / "bin" / "mullion").read_text(encoding="utf-8")
            self.assertNotIn("someone", mul_wrapper)
            self.assertIn(
                'export LD_LIBRARY_PATH=/opt/phosphor-works/workspace/build/libs"${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"',
                mul_wrapper,
            )
            self.assertIn("export QT_PLUGIN_PATH=/opt/phosphor-works/workspace/build/plugins", mul_wrapper)
            self.assertIn("export QML_IMPORT_PATH=/opt/phosphor-works/workspace/build/qml_install", mul_wrapper)
            self.assertIn('exec /opt/phosphor-works/workspace/build/bin/mullion "$@"', mul_wrapper)

            # Clearing a tool removes its stale launcher.
            np.write_suite_launchers({**state, "suite_binaries": {}, "binaries": {}}, tools=("facet",))
            self.assertFalse((session_dir / "runtime" / "bin" / "facet").exists())

    def test_stage_seam_plugins_copies_go_w_and_respects_priority(self) -> None:
        """Seam plugins are copied (never symlinked) with mode 0o755 in priority order, and env vars are scrubbed/exported."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "suite"
            session_dir = root / "session"
            (session_dir / "runtime").mkdir(parents=True)

            # Main checkout builds (newest mtime, but lower tier than change set and explicit build).
            main_sb = suite / "workspace" / "build"
            (main_sb / "plugins" / "control").mkdir(parents=True)
            (main_sb / "plugins" / "placement-engine").mkdir(parents=True)
            main_place = main_sb / "plugins" / "control" / "placement.so"
            main_place.write_bytes(b"main-placement")
            main_place.chmod(0o777)  # group/world writable source must become 0o755 in staged dir!
            main_snap = main_sb / "plugins" / "placement-engine" / "snapping.so"
            main_snap.write_bytes(b"main-snapping")
            main_auto = main_sb / "plugins" / "placement-engine" / "autotile.so"
            main_auto.write_bytes(b"main-autotile")
            main_scroll_real = main_sb / "plugins" / "placement-engine" / "scrolling.so.1"
            main_scroll_real.write_bytes(b"main-scrolling")
            main_scroll_link = main_sb / "plugins" / "placement-engine" / "scrolling.so"
            main_scroll_link.symlink_to(main_scroll_real)  # symlinked source must be copied as regular file!

            # Phosphor standalone build with settings/modules/phosphor/phosphor.so.
            ph_build = suite / "Phosphor" / "build"
            (ph_build / "settings" / "modules" / "phosphor").mkdir(parents=True)
            ph_so = ph_build / "settings" / "modules" / "phosphor" / "phosphor.so"
            ph_so.write_bytes(b"main-phosphor")

            # Change-set build overrides placement.so even with older mtime.
            cs_build = suite / ".worktrees" / "feat" / "Facet" / "build"
            (cs_build / "plugins" / "control").mkdir(parents=True)
            cs_place = cs_build / "plugins" / "control" / "placement.so"
            cs_place.write_bytes(b"changeset-placement")
            # Explicit build overrides phosphor.so even with older mtime.
            exp_build = root / "explicit-phosphor-build"
            (exp_build / "settings" / "modules" / "phosphor").mkdir(parents=True)
            exp_ph = exp_build / "settings" / "modules" / "phosphor" / "phosphor.so"
            exp_ph.write_bytes(b"explicit-phosphor")

            now = time.time()
            os.utime(cs_place, (now - 500, now - 500))
            os.utime(exp_ph, (now - 500, now - 500))
            os.utime(main_place, (now + 500, now + 500))
            os.utime(ph_so, (now + 500, now + 500))

            # Pre-seed a stale plugin and a symlink target in seam_dir to verify atomic replacement and stale cleanup.
            stale_dir = session_dir / "runtime" / "plugins" / "control"
            stale_dir.mkdir(parents=True)
            (stale_dir / "obsolete.so").write_bytes(b"stale")
            outside_target = root / "do-not-overwrite"
            outside_target.write_bytes(b"untouched")
            (stale_dir / "placement.so").symlink_to(outside_target)

            ctx = np.RepoContext(workspace_dir=suite / "workspace", suite_root=suite, change_set="feat")
            plugin_dir, staged, staged_sources = np.stage_seam_plugins(session_dir, ctx, explicit_builds=[exp_build])

            self.assertEqual(plugin_dir, session_dir / "runtime" / "plugins")
            self.assertEqual(staged["control"], ["phosphor.so", "placement.so"])
            self.assertEqual(staged["placement-engine"], ["autotile.so", "scrolling.so", "snapping.so"])
            self.assertIn(str(cs_place.resolve()), staged_sources)
            self.assertIn(str(exp_ph.resolve()), staged_sources)
            self.assertFalse((stale_dir / "obsolete.so").exists())
            self.assertEqual(outside_target.read_bytes(), b"untouched")

            # Verify contents respect tier priority: explicit > change set > main.
            self.assertEqual((plugin_dir / "control" / "phosphor.so").read_bytes(), b"explicit-phosphor")
            self.assertEqual((plugin_dir / "control" / "placement.so").read_bytes(), b"changeset-placement")
            self.assertEqual((plugin_dir / "placement-engine" / "scrolling.so").read_bytes(), b"main-scrolling")

            # Verify every staged dir and .so is regular (no symlink), user-owned, and go-w (0o755).
            for d in (plugin_dir, plugin_dir / "control", plugin_dir / "placement-engine"):
                st = os.lstat(d)
                self.assertEqual(st.st_uid, os.getuid())
                self.assertEqual(st.st_mode & 0o022, 0, f"{d} must be go-w")
            for seam, names in staged.items():
                for name in names:
                    p = plugin_dir / seam / name
                    st = os.lstat(p)
                    self.assertFalse(os.path.islink(p), f"{p} must be a copy, never a symlink")
                    self.assertTrue(os.path.isfile(p))
                    self.assertEqual(st.st_uid, os.getuid())
                    self.assertEqual(st.st_mode & 0o777, 0o755)

            # Verify host env scrubbing for new env vars.
            scrubbed = np.build_private_env(
                {
                    "HOME": "/home/real",
                    "PHOSPHOR_WORKS_PLUGIN_PATH": "/host/plugins",
                    "PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR": "/host/engine",
                    "MULLION_SOCKET": "/run/user/1000/mullion.sock",
                    "XDG_SESSION_TYPE": "x11",
                    "XCURSOR_PATH": "/home/real/.icons",
                },
                session_dir,
            )
            for key in (
                "PHOSPHOR_WORKS_PLUGIN_PATH",
                "PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR",
                "MULLION_SOCKET",
                "XDG_SESSION_TYPE",
                "XCURSOR_PATH",
            ):
                self.assertNotIn(key, scrubbed)

            # Verify export in client env, env.sh, and sandbox PATH_LIST_VARS translation.
            state = {
                "session": "p1",
                "session_dir": str(session_dir),
                "wayland_display": "wayland-1",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "dbus_address": "unix:path=/tmp/fake-bus",
                "plugin_dir": str(plugin_dir),
                "identity": {
                    "user": "demo",
                    "host": "stage",
                    "bwrap": "/usr/bin/bwrap",
                    "suite_root": str(suite),
                    "account_words": ["someone", "/home/someone"],
                },
            }
            cenv = np.build_client_env(state)
            self.assertEqual(cenv["PHOSPHOR_WORKS_PLUGIN_PATH"], str(plugin_dir))
            self.assertEqual(cenv["PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR"], str(plugin_dir / "placement-engine"))
            env_sh = np.write_env_file(session_dir, state, {"HOME": "/home/real", "XDG_DATA_DIRS": "/usr/share"}).read_text()
            self.assertIn(f"export PHOSPHOR_WORKS_PLUGIN_PATH={plugin_dir}", env_sh)
            self.assertIn(f"export PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR={plugin_dir / 'placement-engine'}", env_sh)

            # Sandbox translates suite paths and drops host account entries in the new PATH_LIST_VARS.
            _cmd, sandbox_env = np.prepare_launch(
                state,
                ["/usr/bin/true"],
                {
                    "PHOSPHOR_WORKS_PLUGIN_PATH": f"{plugin_dir}:{suite}/p:/home/someone/bad",
                    "PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR": f"{plugin_dir}/placement-engine:/home/someone/bad",
                    "XCURSOR_PATH": f"{suite}/cursors:/home/someone/.icons:/usr/share/icons",
                },
            )
            self.assertEqual(sandbox_env["PHOSPHOR_WORKS_PLUGIN_PATH"], f"{plugin_dir}:/opt/phosphor-works/p")
            self.assertEqual(sandbox_env["PHOSPHOR_PLACEMENT_ENGINE_PLUGIN_DIR"], f"{plugin_dir}/placement-engine")
            self.assertEqual(sandbox_env["XCURSOR_PATH"], "/opt/phosphor-works/cursors:/usr/share/icons")

    def test_stage_shared_data_qml_imports_desktop_identity_and_sockets(self) -> None:
        """Shared assets stage cleanly into runtime/share, and desktop identity + sockets export properly."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "suite"
            session_dir = root / "session"
            (session_dir / "runtime").mkdir(parents=True)

            # Shader packs: main checkout + change-set override for surface pack, plus dotfiles/p_generated.glsl.
            for sub, fname, content in (
                ("packs/surface/neon", "shader.frag", "main-surface"),
                ("packs/surface/neon", "p_generated.glsl", "ignore-me"),
                ("packs/surface/neon", ".hidden", "ignore-me"),
                ("packs/animation/fade", "anim.frag", "fade"),
                ("packs/overlay/glow", "over.frag", "glow"),
                ("packs/pointer/ring", "ptr.frag", "ring"),
                ("curves", "ease.json", "{}"),
            ):
                p = suite / "phosphor-shader-packs" / sub / fname
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            wt_surface = suite / ".worktrees" / "de" / "phosphor-shader-packs" / "packs" / "surface" / "neon" / "shader.frag"
            wt_surface.parent.mkdir(parents=True)
            wt_surface.write_text("worktree-surface", encoding="utf-8")

            # Engine libs data.
            for sub, fname in (
                ("data/algorithms", "bsp.luau"),
                ("data/layouts", "grid.json"),
                ("data/scrolling-templates", "columns.json"),
            ):
                p = suite / "phosphor-engine-libs" / sub / fname
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("data", encoding="utf-8")

            # Phosphor placement host + portal conf.
            (suite / "Phosphor" / "data" / "placement-hosts").mkdir(parents=True)
            (suite / "Phosphor" / "data" / "placement-hosts" / "phosphor.json").write_text('{"Id":"phosphor"}', encoding="utf-8")
            (suite / "Phosphor" / "data" / "session").mkdir(parents=True)
            (suite / "Phosphor" / "data" / "session" / "phosphor-portals.conf").write_text("[preferred]\n", encoding="utf-8")

            # Lambent portal + desktop.in template.
            (suite / "Lambent" / "lambent" / "data").mkdir(parents=True)
            (suite / "Lambent" / "lambent" / "data" / "lambent.portal").write_text("[portal]\n", encoding="utf-8")
            (suite / "Lambent" / "lambent" / "data" / "org.phosphor_works.Lambent.desktop.in").write_text(
                "[Desktop Entry]\nName=Lambent\nExec=@KDE_INSTALL_FULL_BINDIR@/lambent\n", encoding="utf-8"
            )

            # Static .desktop files for the other apps.
            for rel in (
                "Afterglow/data/org.phosphor_works.Afterglow.desktop",
                "Facet/data/org.phosphor_works.Facet.desktop",
                "Mullion/mullion/data/org.phosphor_works.Mullion.desktop",
                "Lanthorn/lanthorn/data/org.phosphor_works.Lanthorn.desktop",
                "Lumen/lumen/data/org.phosphor_works.Lumen.desktop",
            ):
                p = suite / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("[Desktop Entry]\nType=Application\n", encoding="utf-8")

            ctx = np.RepoContext(workspace_dir=suite / "workspace", suite_root=suite, change_set="de")
            share_dir = np.stage_shared_data(session_dir, ctx)

            self.assertEqual(share_dir, session_dir / "runtime" / "share")
            self.assertEqual(
                (share_dir / "phosphor-works" / "shaders" / "surface" / "neon" / "shader.frag").read_text(),
                "worktree-surface",
            )
            self.assertFalse((share_dir / "phosphor-works" / "shaders" / "surface" / "neon" / "p_generated.glsl").exists())
            self.assertFalse((share_dir / "phosphor-works" / "shaders" / "surface" / "neon" / ".hidden").exists())
            self.assertTrue((share_dir / "phosphor-works" / "shaders" / "animations" / "fade" / "anim.frag").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "shaders" / "overlays" / "glow" / "over.frag").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "shaders" / "pointer" / "ring" / "ptr.frag").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "curves" / "ease.json").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "algorithms" / "bsp.luau").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "layouts" / "grid.json").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "scrolling-templates" / "columns.json").is_file())
            self.assertTrue((share_dir / "phosphor-works" / "placement-hosts" / "phosphor.json").is_file())
            self.assertTrue((share_dir / "xdg-desktop-portal" / "phosphor-portals.conf").is_file())
            self.assertTrue((share_dir / "xdg-desktop-portal" / "portals" / "lambent.portal").is_file())

            # All 6 .desktop files staged, with Lambent.desktop.in converted to Exec=lambent.
            for app_name in ("Afterglow", "Facet", "Mullion", "Lanthorn", "Lumen", "Lambent"):
                desktop = share_dir / "applications" / f"org.phosphor_works.{app_name}.desktop"
                self.assertTrue(desktop.is_file(), desktop)
                self.assertFalse(desktop.is_symlink(), desktop)
            lambent_desktop = (share_dir / "applications" / "org.phosphor_works.Lambent.desktop").read_text()
            self.assertIn("Exec=lambent", lambent_desktop)
            self.assertNotIn("@KDE_INSTALL_FULL_BINDIR@", lambent_desktop)

            # IPC display socket path matching PhosphorIpc::IpcRouter::displaySocketPath().
            runtime = session_dir / "runtime"
            self.assertEqual(
                np.display_socket_path(runtime, "phosphor-placement", "wayland-99"),
                str(runtime / "phosphor-placement-wayland-99.sock"),
            )
            self.assertEqual(
                np.display_socket_path(runtime, "phosphor-placement", f"{runtime}/wayland-3"),
                str(runtime / "phosphor-placement-wayland-3.sock"),
            )
            self.assertEqual(
                np.display_socket_path(runtime, "phosphor-placement", "way/land:1"),
                str(runtime / "phosphor-placement-way_land_1.sock"),
            )
            self.assertEqual(
                np.display_socket_path(runtime, "phosphor-placement", ""),
                str(runtime / "phosphor-placement-wayland-0.sock"),
            )
            self.assertEqual(np.ipc_display_name("/"), "wayland-0")
            self.assertEqual(np.ipc_display_name("\u00e9"), "__")
            self.assertEqual(np.ipc_display_name("a b..c_d"), "a_b..c_d")
            # 108-byte sockaddr_un::sun_path cap (107 bytes fits, 108 returns "").
            short_rt = Path("/r")
            base_len = len("/r/app-.sock")
            fit_display = "a" * (107 - base_len)
            too_long_display = "a" * (108 - base_len)
            self.assertEqual(np.display_socket_path(short_rt, "app", fit_display), f"/r/app-{fit_display}.sock")
            self.assertEqual(np.display_socket_path(short_rt, "app", too_long_display), "")

            # _copy_data_tree skips symlinked directories and unlinks symlink targets before copying.
            tree_src = root / "tree-src"
            tree_dst = root / "tree-dst"
            outside_dir = root / "outside-dir"
            outside_dir.mkdir()
            (outside_dir / "secret.txt").write_text("secret", encoding="utf-8")
            outside_file = root / "outside-file.txt"
            outside_file.write_text("untouched", encoding="utf-8")
            tree_src.mkdir()
            (tree_src / "good.txt").write_text("fresh", encoding="utf-8")
            (tree_src / "dir-link").symlink_to(outside_dir)
            tree_dst.mkdir()
            (tree_dst / "good.txt").symlink_to(outside_file)
            np._copy_data_tree(tree_src, tree_dst)
            self.assertFalse((tree_dst / "dir-link").exists())
            self.assertFalse((tree_dst / "good.txt").is_symlink())
            self.assertEqual((tree_dst / "good.txt").read_text(encoding="utf-8"), "fresh")
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "untouched")

            # QML_IMPORT_PATH discovery + client env + env.sh exports.
            qml_dir = suite / "Facet" / "build" / "qml_install"
            qml_dir.mkdir(parents=True)
            facet_bin = write_executable(suite / "Facet" / "build" / "bin" / "facet", "#!/bin/sh\n")
            qml_paths = np.resolve_qml_import_paths([facet_bin], ctx)
            self.assertEqual(qml_paths, [str(qml_dir.resolve())])

            # Create a real UNIX socket for phosphor-appearance.sock to test detection.
            app_sock_path = runtime / "phosphor-appearance.sock"
            sock = np.socket.socket(np.socket.AF_UNIX, np.socket.SOCK_STREAM)
            try:
                sock.bind(str(app_sock_path))
                state = {
                    "session": "s1",
                    "session_dir": str(session_dir),
                    "wayland_display": "wayland-99",
                    "phosphor_socket": str(runtime / "phosphor-ipc.sock"),
                    "placement_socket": str(runtime / "phosphor-placement-wayland-99.sock"),
                    "lambent_socket": str(runtime / "lambent.sock"),
                    "dbus_address": "unix:path=/tmp/fake-bus",
                    "share_dir": str(share_dir),
                    "qml_import_paths": qml_paths,
                }
                cenv = np.build_client_env(state)
                self.assertEqual(cenv["XDG_CURRENT_DESKTOP"], "Phosphor")
                self.assertEqual(cenv["XDG_SESSION_TYPE"], "wayland")
                self.assertEqual(cenv["XDG_DATA_DIRS"].split(":")[0], str(share_dir))
                self.assertEqual(cenv["QML_IMPORT_PATH"].split(":")[0], str(qml_dir.resolve()))
                self.assertEqual(cenv["PHOSPHOR_PLACEMENT_SOCKET"], str(runtime / "phosphor-placement-wayland-99.sock"))
                self.assertEqual(cenv["PHOSPHOR_APPEARANCE_SOCKET"], str(app_sock_path))

                env_sh = np.write_env_file(session_dir, state, {"HOME": "/home/real", "XDG_DATA_DIRS": "/usr/share"}).read_text()
                self.assertIn("export XDG_CURRENT_DESKTOP=Phosphor", env_sh)
                self.assertIn("export XDG_SESSION_TYPE=wayland", env_sh)
                self.assertIn(f"export XDG_DATA_DIRS={share_dir}:/usr/share", env_sh)
                self.assertIn(f"export QML_IMPORT_PATH={qml_dir.resolve()}", env_sh)
                self.assertIn(f"export PHOSPHOR_PLACEMENT_SOCKET={runtime / 'phosphor-placement-wayland-99.sock'}", env_sh)
                self.assertIn(f"export PHOSPHOR_APPEARANCE_SOCKET={app_sock_path}", env_sh)
            finally:
                sock.close()

    def test_compositor_kiosk_command_and_portal_discovery(self) -> None:
        """build_compositor_command formats --kiosk -- <cmd> and find_xdg_desktop_portal checks standard paths."""
        cmd = np.build_compositor_command(
            "/b/phosphor", "headless", ["1280x720"], extra_args=["--extra"], kiosk_cmd=["/b/lanthorn"]
        )
        self.assertEqual(cmd[-4:], ["--kiosk", "--extra", "--", "/b/lanthorn"])

        with tempfile.TemporaryDirectory() as tmp:
            fake_portal = write_executable(Path(tmp) / "xdg-desktop-portal", "#!/bin/sh\n")
            with mock.patch.object(np, "PORTAL_SEARCH_PATHS", (str(fake_portal),)):
                self.assertEqual(np.find_xdg_desktop_portal(), fake_portal)
            with mock.patch.object(np, "PORTAL_SEARCH_PATHS", ("/nonexistent/portal",)), \
                    mock.patch.object(np.shutil, "which", return_value=str(fake_portal)):
                self.assertEqual(np.find_xdg_desktop_portal(), fake_portal)
            with mock.patch.object(np, "PORTAL_SEARCH_PATHS", ("/nonexistent/portal",)), \
                    mock.patch.object(np.shutil, "which", return_value=None):
                self.assertIsNone(np.find_xdg_desktop_portal())

    def test_greeter_portal_and_de_lifecycle(self) -> None:
        """--greeter, --portal, and --de modes validate flags, propagate env, track PIDs, and clean up cleanly."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bins = root / "bins"
            mocks = write_mocks(bins)
            # Mock lambent that also binds phosphor-appearance.sock.
            mock_lambent_de = write_executable(
                bins / "lambent-de",
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import json, os, signal, socket, time
                    from pathlib import Path
                    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
                    Path(runtime / "lambent.env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
                    s1 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s1.bind(os.environ["LAMBENT_SOCKET"])
                    s1.listen(5)
                    s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s2.bind(str(runtime / "phosphor-appearance.sock"))
                    s2.listen(5)
                    running = True
                    def stop(_sig, _frame):
                        global running
                        running = False
                    signal.signal(signal.SIGTERM, stop)
                    while running:
                        time.sleep(0.05)
                    s1.close()
                    s2.close()
                    """
                ),
            )
            mock_lanthorn = write_executable(bins / "lanthorn", "#!/bin/sh\nexec sleep 30\n")
            mock_portal = write_executable(
                bins / "xdg-desktop-portal",
                textwrap.dedent(
                    """\
                    #!/usr/bin/env python3
                    import json, os, signal, time
                    from pathlib import Path
                    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
                    Path(runtime / "portal.env.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
                    print("portal ready", flush=True)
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

            base = [sys.executable, str(TOOL_PATH)]

            # 1. --greeter rejects --shell, --de, and --portal.
            for conflict in ("--shell", "--de", "--portal"):
                res = subprocess.run(
                    [*base, "start", "--session", "gbad", "--dir", str(root / "gbad"),
                     "--phosphor-bin", str(mocks["phosphor"]), "--lanthorn-bin", str(mock_lanthorn),
                     "--greeter", conflict],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertNotEqual(res.returncode, 0, conflict)
                self.assertIn("--greeter cannot be combined", res.stderr)

            # 2. --greeter starts Phosphor with --kiosk -- <lanthorn-bin> and leaves placement_socket empty.
            g_dir = root / "sessions" / "greeter"
            g_where = ["--session", "greeter", "--dir", str(g_dir)]
            g_start = subprocess.run(
                [*base, "start", *g_where, "--phosphor-bin", str(mocks["phosphor"]),
                 "--lanthorn-bin", str(mock_lanthorn), "--greeter", "--json"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if g_start.returncode != 0 and any(m in g_start.stderr for m in ("Operation not permitted", "Permission denied")):
                self.skipTest(f"sandbox denied dbus-daemon socket bind: {g_start.stderr}")
            self.assertEqual(g_start.returncode, 0, g_start.stderr)
            try:
                g_state = json.loads(g_start.stdout)
                self.assertTrue(g_state["greeter"])
                self.assertEqual(g_state["placement_socket"], "")
                comp_args = json.loads((g_dir / "runtime" / "phosphor.args.json").read_text(encoding="utf-8"))
                self.assertEqual(comp_args[-3:], ["--kiosk", "--", str(mock_lanthorn.resolve())])
                g_status = json.loads(
                    subprocess.run(
                        [*base, "status", *g_where, "--json"], capture_output=True, text=True, timeout=30, check=True
                    ).stdout
                )
                self.assertTrue(g_status["greeter"])
            finally:
                subprocess.run([*base, "stop", *g_where, "--clean"], capture_output=True, timeout=30, check=False)

            # 3. --de with portal starts shell + portal, propagates env, tracks portal PID, logs portal, and cleans up.
            de_dir = root / "sessions" / "de1"
            de_where = ["--session", "de1", "--dir", str(de_dir)]
            real_popen = subprocess.Popen
            spawned: list[subprocess.Popen[Any]] = []

            def track_popen(*p_args: Any, **p_kwargs: Any) -> subprocess.Popen[Any]:
                proc = real_popen(*p_args, **p_kwargs)
                spawned.append(proc)
                return proc

            with mock.patch.object(np, "find_xdg_desktop_portal", return_value=mock_portal), \
                    mock.patch.object(np.subprocess, "Popen", side_effect=track_popen):
                buf = io.StringIO()
                err_de1 = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err_de1):
                    code = np.main([
                        "start", *de_where, "--de",
                        "--phosphor-bin", str(mocks["phosphor"]),
                        "--lambent-bin", str(mock_lambent_de),
                        "--json",
                    ])
            self.assertEqual(code, 0, err_de1.getvalue())
            de_state = json.loads(buf.getvalue())
            try:
                self.assertTrue(de_state["de_mode"])
                self.assertIsNotNone(de_state["portal_pid"])
                self.assertEqual(de_state["placement_socket"], str(de_dir / "runtime" / "phosphor-placement-wayland-99.sock"))
                self.assertEqual(de_state["appearance_socket"], str(de_dir / "runtime" / "phosphor-appearance.sock"))

                # Wait briefly for mock portal to write portal.env.json.
                portal_env_file = de_dir / "runtime" / "portal.env.json"
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not portal_env_file.is_file():
                    time.sleep(0.05)
                self.assertTrue(portal_env_file.is_file(), "mock portal did not start")
                portal_env = json.loads(portal_env_file.read_text(encoding="utf-8"))
                self.assertEqual(portal_env["XDG_CURRENT_DESKTOP"], "Phosphor")
                self.assertEqual(portal_env["XDG_SESSION_TYPE"], "wayland")
                self.assertEqual(portal_env["DBUS_SESSION_BUS_ADDRESS"], de_state["dbus_address"])
                self.assertEqual(portal_env["XDG_DATA_DIRS"].split(":")[0], de_state["share_dir"])

                # status --json and logs portal both work.
                st_out = io.StringIO()
                with contextlib.redirect_stdout(st_out):
                    self.assertEqual(np.main(["status", *de_where, "--json"]), 0)
                st_json = json.loads(st_out.getvalue())
                self.assertTrue(st_json["de_mode"])
                self.assertTrue(st_json["portal"]["running"])
                self.assertEqual(st_json["portal_pid"], de_state["portal_pid"])
                self.assertEqual(st_json["plugin_dir"], de_state["plugin_dir"])
                self.assertEqual(st_json["share_dir"], de_state["share_dir"])

                log_out = io.StringIO()
                with contextlib.redirect_stdout(log_out):
                    self.assertEqual(np.main(["logs", *de_where, "portal"]), 0)
                self.assertIn("portal ready", log_out.getvalue())
            finally:
                with contextlib.redirect_stdout(io.StringIO()):
                    np.main(["stop", *de_where, "--clean"])
                for p in spawned:
                    p.wait(timeout=5)
                spawned.clear()
            self.assertFalse(np.process_matches(de_state["portal_pid"], de_state["processes"]["portal"]["pid_start"]))

            # 4. --de warns cleanly when xdg-desktop-portal is absent. Explicit --portal fails cleanly.
            de2_dir = root / "sessions" / "de2"
            de2_where = ["--session", "de2", "--dir", str(de2_dir)]
            with mock.patch.object(np, "find_xdg_desktop_portal", return_value=None), \
                    mock.patch.object(np.subprocess, "Popen", side_effect=track_popen):
                err_portal = io.StringIO()
                with contextlib.redirect_stderr(err_portal):
                    bad_code = np.main(["start", *de2_where, "--portal", "--phosphor-bin", str(mocks["phosphor"])])
                self.assertEqual(bad_code, 1)
                self.assertIn("xdg-desktop-portal not found", err_portal.getvalue())

                out_de2 = io.StringIO()
                err_de2 = io.StringIO()
                with contextlib.redirect_stdout(out_de2), contextlib.redirect_stderr(err_de2):
                    ok_code = np.main([
                        "start", *de2_where, "--de",
                        "--phosphor-bin", str(mocks["phosphor"]),
                        "--lambent-bin", str(mocks["lambent"]),
                        "--json",
                    ])
                try:
                    self.assertEqual(ok_code, 0, err_de2.getvalue())
                    self.assertIn("warning: xdg-desktop-portal not found", err_de2.getvalue())
                    de2_state = json.loads(out_de2.getvalue())
                    self.assertTrue(de2_state["de_mode"])
                    self.assertIsNone(de2_state["portal_pid"])
                    self.assertIsNone(de2_state["processes"]["portal"])
                finally:
                    with contextlib.redirect_stdout(io.StringIO()):
                        np.main(["stop", *de2_where, "--clean"])
                    for p in spawned:
                        p.wait(timeout=5)
                    spawned.clear()

            # 5. Early-exiting portal fails explicit --portal with log tail and warns/continues under --de.
            bad_portal = write_executable(
                bins / "bad-portal",
                "#!/bin/sh\necho 'portal exploded on startup'\nexit 7\n",
            )
            de3_dir = root / "sessions" / "de3"
            de3_where = ["--session", "de3", "--dir", str(de3_dir)]
            with mock.patch.object(np, "find_xdg_desktop_portal", return_value=bad_portal), \
                    mock.patch.object(np.subprocess, "Popen", side_effect=track_popen):
                err_p = io.StringIO()
                with contextlib.redirect_stderr(err_p):
                    bad_p_code = np.main([
                        "start", *de3_where, "--portal",
                        "--phosphor-bin", str(mocks["phosphor"]),
                    ])
                for p in spawned:
                    p.wait(timeout=5)
                spawned.clear()
                self.assertEqual(bad_p_code, 1)
                self.assertIn("xdg-desktop-portal exited early", err_p.getvalue())
                self.assertIn("portal exploded on startup", err_p.getvalue())

                out_de3 = io.StringIO()
                err_de3 = io.StringIO()
                with contextlib.redirect_stdout(out_de3), contextlib.redirect_stderr(err_de3):
                    ok_de3_code = np.main([
                        "start", *de3_where, "--de",
                        "--phosphor-bin", str(mocks["phosphor"]),
                        "--lambent-bin", str(mocks["lambent"]),
                        "--json",
                    ])
                try:
                    self.assertEqual(ok_de3_code, 0, err_de3.getvalue())
                    self.assertIn("xdg-desktop-portal exited early", err_de3.getvalue())
                    self.assertIn("portal exploded on startup", err_de3.getvalue())
                    de3_state = json.loads(out_de3.getvalue())
                    self.assertTrue(de3_state["de_mode"])
                    self.assertIsNone(de3_state["portal_pid"])
                    self.assertIsNone(de3_state["processes"]["portal"])
                finally:
                    with contextlib.redirect_stdout(io.StringIO()):
                        np.main(["stop", *de3_where, "--clean"])
                    for p in spawned:
                        p.wait(timeout=5)
                    spawned.clear()

    def test_cmd_start_auto_discovered_main_phosphor_does_not_beat_changeset_plugin(self) -> None:
        """Auto-discovered main-checkout phosphor must not promote main plugins over change-set plugins."""
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "suite"
            main_sb = suite / "workspace" / "build"
            (main_sb / "bin").mkdir(parents=True)
            (main_sb / "CMakeCache.txt").write_text("CMAKE_BUILD_TYPE:STRING=Debug\n", encoding="utf-8")
            mocks = write_mocks(main_sb / "bin")
            (main_sb / "plugins" / "control").mkdir(parents=True)
            main_plugin = main_sb / "plugins" / "control" / "placement.so"
            main_plugin.write_bytes(b"main-placement")

            cs_build = suite / ".worktrees" / "feat" / "Facet" / "build"
            (cs_build / "plugins" / "control").mkdir(parents=True)
            cs_plugin = cs_build / "plugins" / "control" / "placement.so"
            cs_plugin.write_bytes(b"changeset-placement")

            # Give main plugin a newer mtime so tier priority (not mtime) decides.
            now = time.time()
            os.utime(cs_plugin, (now - 500, now - 500))
            os.utime(main_plugin, (now + 500, now + 500))

            session_dir = root / "sessions" / "tier"
            ctx = np.RepoContext(workspace_dir=suite / "workspace", suite_root=suite, change_set="feat")
            real_popen = subprocess.Popen
            spawned: list[subprocess.Popen[Any]] = []

            def track_popen(*p_args: Any, **p_kwargs: Any) -> subprocess.Popen[Any]:
                proc = real_popen(*p_args, **p_kwargs)
                spawned.append(proc)
                return proc

            with mock.patch.object(np, "detect_repo_context", return_value=ctx), \
                    mock.patch.object(np.subprocess, "Popen", side_effect=track_popen):
                out = io.StringIO()
                err = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = np.main(["start", "--session", "tier", "--dir", str(session_dir), "--json"])
            try:
                if code != 0 and any(m in err.getvalue() for m in ("Operation not permitted", "Permission denied")):
                    self.skipTest(f"sandbox denied dbus-daemon socket bind: {err.getvalue()}")
                self.assertEqual(code, 0, err.getvalue())
                st = json.loads(out.getvalue())
                self.assertEqual(Path(st["binaries"]["phosphor"]).resolve(), mocks["phosphor"].resolve())
                self.assertEqual(
                    (session_dir / "runtime" / "plugins" / "control" / "placement.so").read_bytes(),
                    b"changeset-placement",
                )
            finally:
                with contextlib.redirect_stdout(io.StringIO()):
                    np.main(["stop", "--session", "tier", "--dir", str(session_dir), "--clean"])
                for p in spawned:
                    p.wait(timeout=5)
                spawned.clear()

    def test_sandbox_staged_plugin_runpath_and_extra_binds(self) -> None:
        """prepare_launch collects staged ELF plugin DT_RUNPATH dirs and binds allowed out-of-suite dirs."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "home" / "someone" / "pw"
            session_dir = root / "run" / "s1"
            (session_dir / "runtime").mkdir(parents=True)

            # In-suite staged ELF plugin with DT_RUNPATH pointing to suite build libs.
            in_libs = suite / "workspace" / "build" / "plugin_libs"
            write_elf(in_libs / "libSeamIn.so", [], "")
            in_plugin = write_elf(
                suite / "workspace" / "build" / "plugins" / "control" / "in_seam.so",
                ["libSeamIn.so"],
                "$ORIGIN/../../plugin_libs",
            )

            # Out-of-suite (allowed) staged ELF plugin with DT_RUNPATH pointing to external build libs.
            ext_root = root / "ext-build"
            ext_libs = ext_root / "libs"
            write_elf(ext_libs / "libSeamExt.so", [], "")
            ext_plugin = write_elf(
                ext_root / "plugins" / "placement-engine" / "ext_seam.so",
                ["libSeamExt.so"],
                str(ext_libs),
            )

            # Out-of-suite suite_binary + qml_import_paths + qt_plugin_paths (allowed vs refused).
            ext_app_libs = root / "ext-app" / "libs"
            write_elf(ext_app_libs / "libExtApp.so", [], "")
            ext_app = write_elf(root / "ext-app" / "bin" / "mullion", ["libExtApp.so"], str(ext_app_libs))
            ext_qml = root / "ext-qml"
            ext_qml.mkdir()
            ext_qt = root / "ext-qt"
            ext_qt.mkdir()
            refused_qml = root / "home" / "someone" / "other-qml"
            refused_qml.mkdir(parents=True)

            # Out-of-suite cmd[0] with sibling plugins/ and qml_install/ directories.
            ext_cmd_root = root / "ext-cmd"
            ext_cmd = write_executable(ext_cmd_root / "bin" / "custom-app", "#!/bin/sh\n")
            ext_cmd_plugins = ext_cmd_root / "plugins"
            ext_cmd_plugins.mkdir()
            ext_cmd_qml = ext_cmd_root / "qml_install"
            ext_cmd_qml.mkdir()

            state: dict[str, Any] = {
                "session": "s1",
                "session_dir": str(session_dir),
                "wayland_display": "wayland-1",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "dbus_address": "unix:path=/tmp/fake-bus",
                "staged_plugin_sources": [str(in_plugin.resolve()), str(ext_plugin.resolve())],
                "binaries": {},
                "suite_binaries": {"mullion": str(ext_app)},
                "qml_import_paths": [str(ext_qml), str(refused_qml)],
                "qt_plugin_paths": [str(ext_qt)],
                "identity": {
                    "user": "demo",
                    "host": "stage",
                    "bwrap": "/usr/bin/bwrap",
                    "suite_root": str(suite),
                    "account_words": ["someone", str(root / "home" / "someone")],
                },
            }

            wrapped_cmd, sandbox_env = np.prepare_launch(state, [str(ext_cmd)], {})
            ld_entries = sandbox_env.get("LD_LIBRARY_PATH", "").split(":")
            self.assertIn("/opt/phosphor-works/workspace/build/plugin_libs", ld_entries)
            self.assertIn(str(ext_libs), ld_entries)

            # Out-of-suite allowed dirs are bound in bwrap args. The refused dir is not.
            bound_paths = {wrapped_cmd[i + 1] for i, tok in enumerate(wrapped_cmd) if tok == "--bind" and i + 1 < len(wrapped_cmd)}
            self.assertIn(str(ext_libs), bound_paths)
            self.assertIn(str(ext_app.parent), bound_paths)
            self.assertIn(str(ext_app_libs), bound_paths)
            self.assertIn(str(ext_qml), bound_paths)
            self.assertIn(str(ext_qt), bound_paths)
            self.assertIn(str(ext_cmd_plugins), bound_paths)
            self.assertIn(str(ext_cmd_qml), bound_paths)
            self.assertNotIn(str(refused_qml), bound_paths)

            # Launcher wrapper prepends LD_LIBRARY_PATH rather than overwriting inherited plugin lib dirs.
            np.write_suite_launchers(state, tools=("mullion",))
            wrapper_text = (session_dir / "runtime" / "bin" / "mullion").read_text(encoding="utf-8")
            self.assertIn(
                f'export LD_LIBRARY_PATH={ext_app_libs}"${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"',
                wrapper_text,
            )

    def test_shell_restart_updates_and_clears_lambentctl_and_appearance_socket(self) -> None:
        """_launch_lambent updates/unlinks suite_binaries['lambentctl'] and polls late-bound appearance socket."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            suite = root / "suite"
            session_dir = root / "session"
            (session_dir / "runtime").mkdir(parents=True)
            ctx = np.RepoContext(workspace_dir=suite / "workspace", suite_root=suite, change_set=None)

            def make_lambent(folder: Path, *, with_ctl: bool, late_appearance: bool) -> tuple[Path, Path | None]:
                bin_path = write_executable(
                    folder / "lambent",
                    textwrap.dedent(
                        f"""\
                        #!/usr/bin/env python3
                        import os, signal, socket, time
                        from pathlib import Path
                        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
                        s1 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        s1.bind(os.environ["LAMBENT_SOCKET"])
                        s1.listen(5)
                        s2 = None
                        if {late_appearance!r}:
                            time.sleep(0.12)
                            s2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                            s2.bind(str(runtime / "phosphor-appearance.sock"))
                            s2.listen(5)
                        running = True
                        def stop(_sig, _frame):
                            global running
                            running = False
                        signal.signal(signal.SIGTERM, stop)
                        while running:
                            time.sleep(0.05)
                        s1.close()
                        if s2:
                            s2.close()
                        """
                    ),
                )
                ctl_path = write_executable(folder / "lambentctl", "#!/bin/sh\n") if with_ctl else None
                return bin_path, ctl_path

            build1 = root / "build1" / "bin"
            build2 = root / "build2" / "bin"
            build3 = root / "build3" / "bin"
            l1, ctl1 = make_lambent(build1, with_ctl=True, late_appearance=True)
            l2, ctl2 = make_lambent(build2, with_ctl=True, late_appearance=False)
            l3, _ = make_lambent(build3, with_ctl=False, late_appearance=False)

            # Seed a stale phosphor-appearance.sock to confirm _launch_lambent unlinks it before spawning.
            stale_app = session_dir / "runtime" / "phosphor-appearance.sock"
            stale_app.write_text("stale-not-a-socket", encoding="utf-8")

            state: dict[str, Any] = {
                "session": "sh-restart",
                "session_dir": str(session_dir),
                "wayland_display": "wayland-1",
                "phosphor_socket": str(session_dir / "runtime" / "phosphor-ipc.sock"),
                "lambent_socket": str(session_dir / "runtime" / "lambent.sock"),
                "appearance_socket": "",
                "dbus_address": "unix:path=/tmp/fake-bus",
                "binaries": {"lambent": str(l1), "lambentctl": str(ctl1)},
                "suite_binaries": {"lambentctl": str(ctl1)},
                "processes": {"shell": None},
            }

            procs: list[subprocess.Popen[Any]] = []
            try:
                # 1. Start build1 (late-bound appearance socket + ctl1).
                with contextlib.redirect_stderr(io.StringIO()):
                    entry1, proc1 = np._launch_lambent(
                        state, ctx, lambent=np.BinaryChoice("lambent", l1, None, "test"), seed_shell=False, timeout=5.0
                    )
                procs.append(proc1)
                self.assertEqual(state["appearance_socket"], str(stale_app))
                self.assertEqual(state["suite_binaries"]["lambentctl"], str(ctl1.resolve()))
                self.assertIn(str(ctl1.resolve()), (session_dir / "runtime" / "bin" / "lambentctl").read_text())

                # 2. Restart onto build2 (new ctl2, no appearance socket). Stale socket must be unlinked.
                with contextlib.redirect_stderr(io.StringIO()):
                    entry2, proc2 = np._launch_lambent(
                        state, ctx, lambent=np.BinaryChoice("lambent", l2, None, "test"), seed_shell=False, timeout=5.0
                    )
                procs.append(proc2)
                self.assertEqual(state["appearance_socket"], "")
                self.assertEqual(state["suite_binaries"]["lambentctl"], str(ctl2.resolve()))
                self.assertIn(str(ctl2.resolve()), (session_dir / "runtime" / "bin" / "lambentctl").read_text())

                # 3. Restart onto build3 (no lambentctl). Both suite_binaries entry and launcher must be cleared.
                with contextlib.redirect_stderr(io.StringIO()), \
                        mock.patch.object(np.shutil, "which", return_value=None):
                    entry3, proc3 = np._launch_lambent(
                        state, ctx, lambent=np.BinaryChoice("lambent", l3, None, "test"), seed_shell=False, timeout=5.0
                    )
                procs.append(proc3)
                self.assertNotIn("lambentctl", state["binaries"])
                self.assertNotIn("lambentctl", state["suite_binaries"])
                self.assertFalse((session_dir / "runtime" / "bin" / "lambentctl").exists())
                np.stop_recorded_process(entry3, proc=proc3)
            finally:
                for p in procs:
                    if p.poll() is None:
                        p.terminate()
                    p.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
