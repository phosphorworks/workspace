#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and lifecycle tests for workspace/tools/nested-phosphor."""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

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
            for forbidden in (
                "WAYLAND_DISPLAY",
                "DISPLAY",
                "DBUS_SESSION_BUS_ADDRESS",
                "DBUS_SYSTEM_BUS_ADDRESS",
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
            wt_bin = write_executable(root / ".worktrees" / "s1" / "Lambent" / "build" / "bin" / "lambent", "#!/bin/sh\n")
            write_executable(root / "Lambent" / "build" / "bin" / "lambent", "#!/bin/sh\n")
            ctx = np.RepoContext(workspace_dir=root / "workspace", suite_root=root, change_set="s1")
            resolved = np.resolve_suite_binary("lambent", ctx)
            self.assertEqual(resolved, wt_bin.resolve())


class NestedPhosphorLifecycleTests(unittest.TestCase):
    def test_full_mock_session_lifecycle(self) -> None:
        if not shutil.which("dbus-daemon"):
            self.skipTest("dbus-daemon not available")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bins = root / "bins"
            session_dir = root / "sessions" / "s1"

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

            env = os.environ.copy()
            env["AFTERGLOW_PANE_ID"] = "999"
            env["DISPLAY"] = ":99"
            env["WAYLAND_DISPLAY"] = "host-wayland-0"
            env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/host/bus"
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

                # Verify lambent environment.
                shell_env = json.loads((session_dir / "runtime" / "lambent.env.json").read_text(encoding="utf-8"))
                self.assertEqual(shell_env["QT_QPA_PLATFORM"], "wayland")
                self.assertEqual(shell_env["WAYLAND_DISPLAY"], "wayland-99")
                self.assertEqual(shell_env["PHOSPHOR_SOCKET"], state["phosphor_socket"])
                self.assertEqual(shell_env["DBUS_SESSION_BUS_ADDRESS"], state["dbus_address"])
                self.assertNotIn("AFTERGLOW_PANE_ID", shell_env)
                self.assertNotIn("DISPLAY", shell_env)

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

                # Ensure phosphorctl/lambentctl mock paths exist (silence unused var warnings).
                self.assertTrue(mock_phosphorctl.exists() and mock_lambentctl.exists())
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
                for key in ("compositor", "dbus"):
                    rec = state["processes"][key]
                    self.assertFalse(np.process_matches(rec["pid"], rec["pid_start"]))


if __name__ == "__main__":
    unittest.main()
