#!/usr/bin/env python3
"""Unit tests for llama_tray.py (run with: python3 -m unittest -v)."""

import http.client
import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

import llama_tray

# Offscreen platform so Qt runs without a display/X11.
# Must be set BEFORE the QApplication is created.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_app: QApplication | None = None


def get_app() -> QApplication:
    """A single QApplication shared by all tests (Qt allows one per process)."""
    global _app
    if _app is None:
        instance = QApplication.instance()
        _app = instance if isinstance(instance, QApplication) else QApplication([])
    return _app


# ------------------------------------------------------------------ make_icon
class TestMakeIcon(unittest.TestCase):
    def setUp(self):
        get_app()

    def test_running_icon_is_valid(self):
        icon = llama_tray.make_icon(True)
        self.assertFalse(icon.isNull())
        pixmap = icon.pixmap(64, 64)
        self.assertFalse(pixmap.isNull())

    def test_stopped_icon_is_valid(self):
        icon = llama_tray.make_icon(False)
        self.assertFalse(icon.isNull())

    def test_icons_differ_between_states(self):
        running = llama_tray.make_icon(True).pixmap(64, 64).toImage()
        stopped = llama_tray.make_icon(False).pixmap(64, 64).toImage()
        self.assertNotEqual(running, stopped)

    @staticmethod
    def _pixel_colors(image):
        colors = set()
        for x in range(image.width()):
            for y in range(image.height()):
                c = image.pixelColor(x, y)
                colors.add((c.red(), c.green(), c.blue()))
        return colors

    def test_running_icon_uses_dark_green_text(self):
        image = llama_tray.make_icon(True).pixmap(64, 64).toImage()
        colors = self._pixel_colors(image)
        expected = QColor(llama_tray.COLOR_RUNNING_TEXT)
        rgb = (expected.red(), expected.green(), expected.blue())
        self.assertIn(rgb, colors)
        # White text must not be used on the green circle.
        self.assertNotIn((255, 255, 255), colors)

    def test_stopped_icon_uses_dark_red_text(self):
        image = llama_tray.make_icon(False).pixmap(64, 64).toImage()
        colors = self._pixel_colors(image)
        expected = QColor(llama_tray.COLOR_STOPPED_TEXT)
        rgb = (expected.red(), expected.green(), expected.blue())
        self.assertIn(rgb, colors)
        # White text must not be used on the red circle.
        self.assertNotIn((255, 255, 255), colors)

    def test_icon_text_is_vertically_centered(self):
        image = llama_tray.make_icon(True).pixmap(64, 64).toImage()
        circle = QColor(llama_tray.COLOR_RUNNING)
        text = QColor(llama_tray.COLOR_RUNNING_TEXT)
        # Ink pixels sit between circle and text color; split the difference
        # on the green channel (circle ~204, text ~69).
        threshold = (circle.green() + text.green()) // 2
        min_y, max_y = image.height(), -1
        for y in range(image.height()):
            for x in range(image.width()):
                c = image.pixelColor(x, y)
                if c.alpha() > 0 and c.green() < threshold:
                    min_y = min(min_y, y)
                    max_y = max(max_y, y)
        self.assertGreaterEqual(max_y, min_y)
        # The circle spans the full canvas; the ink center must match the
        # canvas center (31.5) within antialiasing tolerance.
        self.assertLessEqual(abs((min_y + max_y) / 2 - 31.5), 2)


# ------------------------------------------------------------------ server_running
class TestServerRunning(unittest.TestCase):
    def _patch_conn(self, status=200, side_effect=None, body=b""):
        """Patch HTTP(S)Connection in llama_tray; returns the mock connection."""
        conn = MagicMock()
        conn.getresponse.return_value.status = status
        conn.getresponse.return_value.read.return_value = body
        if side_effect:
            conn.request.side_effect = side_effect
        patcher = patch.object(
            llama_tray.http.client, "HTTPConnection", return_value=conn
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return conn

    def test_returns_true_on_200(self):
        self._patch_conn(status=200)
        self.assertTrue(llama_tray.server_running())

    def test_returns_false_on_non_200(self):
        self._patch_conn(status=500)
        self.assertFalse(llama_tray.server_running())

    def test_check_server_reports_busy_on_no_slot(self):
        self._patch_conn(
            status=503, body=b'{"status": "no slot available"}'
        )
        self.assertEqual(llama_tray.check_server(), (True, True))

    def test_check_server_not_busy_on_200(self):
        self._patch_conn(status=200, body=b'{"status": "ok"}')
        self.assertEqual(llama_tray.check_server(), (True, False))

    def test_check_server_503_without_no_slot_is_not_running(self):
        self._patch_conn(status=503, body=b'{"status": "starting"}')
        self.assertEqual(llama_tray.check_server(), (False, False))

    def test_returns_false_on_os_error(self):
        self._patch_conn(side_effect=OSError("connection refused"))
        self.assertFalse(llama_tray.server_running())

    def test_returns_false_on_http_exception(self):
        self._patch_conn(side_effect=http.client.HTTPException("bad"))
        self.assertFalse(llama_tray.server_running())

    def test_connection_is_closed(self):
        conn = self._patch_conn(status=200)
        llama_tray.server_running()
        conn.close.assert_called_once()

    def test_connection_closed_even_on_error(self):
        conn = self._patch_conn(side_effect=OSError())
        llama_tray.server_running()
        conn.close.assert_called_once()

    def test_invalid_url_returns_false_without_request(self):
        # health URL without a valid http(s) scheme
        with patch.object(llama_tray, "HEALTH_URL", "ftp://example.com/health"):
            self.assertFalse(llama_tray.server_running())

    def test_uses_https_connection_for_https_url(self):
        conn = MagicMock()
        conn.getresponse.return_value.status = 200
        with (
            patch.object(llama_tray, "HEALTH_URL", "https://example.com/health"),
            patch.object(
                llama_tray.http.client, "HTTPSConnection", return_value=conn
            ) as https_cls,
        ):
            self.assertTrue(llama_tray.server_running())
        https_cls.assert_called_once()

    def test_request_uses_health_path(self):
        conn = self._patch_conn(status=200)
        with patch.object(llama_tray, "HEALTH_URL", "http://127.0.0.1:8080/health"):
            llama_tray.server_running()
        conn.request.assert_called_once_with("GET", "/health")


# ------------------------------------------------------------------ fetchers
class TestFetchers(unittest.TestCase):
    def _patch_conn(self, status=200, body=b""):
        conn = MagicMock()
        conn.getresponse.return_value.status = status
        conn.getresponse.return_value.read.return_value = body
        patcher = patch.object(
            llama_tray.http.client, "HTTPConnection", return_value=conn
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return conn

    def test_fetch_model_info_parses_props(self):
        self._patch_conn(
            body=json.dumps(
                {
                    "model_path": "/models/Qwen3-14B-Q8_K_M.gguf",
                    "default_generation_settings": {"n_ctx": 32768},
                }
            ).encode()
        )
        info = llama_tray.fetch_model_info()
        self.assertEqual(info, {"name": "Qwen3-14B-Q8_K_M.gguf", "n_ctx": 32768})

    def test_fetch_model_info_returns_none_on_error(self):
        self._patch_conn(status=404)
        self.assertIsNone(llama_tray.fetch_model_info())

    def test_fetch_model_info_returns_none_on_invalid_json(self):
        self._patch_conn(body=b"not json")
        self.assertIsNone(llama_tray.fetch_model_info())

    def test_fetch_kv_usage_parses_ratio(self):
        self._patch_conn(
            body=b"# help\nllama_kv_self_usage_ratio 0.78\nllama_busy 0\n"
        )
        usage = llama_tray.fetch_kv_usage()
        self.assertIsNotNone(usage)
        self.assertAlmostEqual(usage, 0.78)  # type: ignore[arg-type]

    def test_fetch_kv_usage_none_when_metric_missing(self):
        self._patch_conn(body=b"llama_tokens_predicted 42\n")
        self.assertIsNone(llama_tray.fetch_kv_usage())

    def test_fetch_kv_usage_none_on_error(self):
        self._patch_conn(status=404)
        self.assertIsNone(llama_tray.fetch_kv_usage())


# ------------------------------------------------------------------ uptime
class TestFormatUptime(unittest.TestCase):
    def test_format_uptime(self):
        self.assertEqual(llama_tray.format_uptime(90), "1 min")
        self.assertEqual(llama_tray.format_uptime(2 * 3600 + 15 * 60), "2 h 15 min")
        self.assertEqual(llama_tray.format_uptime(86400 + 3 * 3600), "1 d 3 h")


# ------------------------------------------------------------------ open_logs
class TestOpenLogs(unittest.TestCase):
    def test_uses_konsole_when_available(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(llama_tray.shutil, "which", return_value="/usr/bin/konsole"),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        popen.assert_called_once()
        self.assertEqual(
            popen.call_args[0][0],
            ["konsole", "-e", "tail", "-n", "50", "-f", "llama-server.log"],
        )

    def test_falls_back_to_gnome_terminal(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(
                llama_tray.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/gnome-terminal" if name == "gnome-terminal" else None
                ),
            ),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        popen.assert_called_once()
        self.assertEqual(
            popen.call_args[0][0],
            [
                "gnome-terminal", "--",
                "tail", "-n", "50", "-f", "llama-server.log",
            ],
        )

    def test_falls_back_to_x_terminal_emulator(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(
                llama_tray.shutil,
                "which",
                side_effect=lambda name: (
                    "/usr/bin/xte" if name == "x-terminal-emulator" else None
                ),
            ),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        popen.assert_called_once()
        self.assertEqual(
            popen.call_args[0][0],
            [
                "x-terminal-emulator", "-e",
                "tail -n 50 -f llama-server.log",
            ],
        )

    def test_terminal_env_strips_ld_library_path(self):
        # A frozen PyInstaller app points LD_LIBRARY_PATH at its bundle
        # dir; terminals must not inherit it or they load the bundled
        # (older) libstdc++ and crash with symbol lookup errors.
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(llama_tray.shutil, "which", return_value="/usr/bin/konsole"),
            patch.object(llama_tray.subprocess, "Popen") as popen,
            patch.dict(os.environ, {"LD_LIBRARY_PATH": "/opt/llama-tray-bundle"}),
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        env = popen.call_args[1]["env"]
        self.assertNotIn("LD_LIBRARY_PATH", env)
        self.assertIn("PATH", env)

    def test_no_terminal_returns_error(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(llama_tray.shutil, "which", return_value=None),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        assert result is not None
        self.assertIn("No terminal emulator found", result)
        popen.assert_not_called()

    def test_missing_log_file_returns_error(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", False),
            patch.object(llama_tray, "LOG_FILE", "missing.log"),
            patch.object(llama_tray.os.path, "exists", return_value=False),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        assert result is not None
        self.assertIn("missing.log", result)
        popen.assert_not_called()


class TestOpenLogsWindows(unittest.TestCase):
    def test_uses_windows_terminal_when_available(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", True),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        popen.assert_called_once_with(
            [
                "wt", "powershell", "-NoExit", "-Command",
                f"Get-Content -Path '{llama_tray.LOG_FILE}' -Wait -Tail 50",
            ]
        )

    def test_falls_back_to_powershell(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", True),
            patch.object(llama_tray.os.path, "exists", return_value=True),
            patch.object(
                llama_tray.subprocess,
                "Popen",
                side_effect=[FileNotFoundError, MagicMock()],
            ) as popen,
        ):
            result = llama_tray.open_logs()
        self.assertIsNone(result)
        self.assertEqual(popen.call_count, 2)
        self.assertEqual(popen.call_args_list[1][0][0][0], "powershell")

    def test_missing_log_file_does_nothing(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", True),
            patch.object(llama_tray.os.path, "exists", return_value=False),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            result = llama_tray.open_logs()
        assert result is not None
        self.assertIn("not found", result)
        popen.assert_not_called()


# ------------------------------------------------------------------ config
class TestConfig(unittest.TestCase):
    def test_load_config_reads_server_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "llama-tray.ini")
            with open(path, "w", encoding="utf-8") as f:
                f.write(
                    "[server]\n"
                    "command = llama-server -m model.gguf\n"
                    "url = http://127.0.0.1:9090/\n"
                )
            with patch.object(
                llama_tray, "_config_candidates", return_value=[path]
            ):
                config = llama_tray._load_config()
        self.assertEqual(config["command"], "llama-server -m model.gguf")
        self.assertEqual(config["url"], "http://127.0.0.1:9090/")

    def test_load_config_missing_file_is_empty(self):
        with patch.object(
            llama_tray,
            "_config_candidates",
            return_value=["/nonexistent/llama-tray.ini"],
        ):
            self.assertEqual(llama_tray._load_config(), {})

    def test_first_existing_candidate_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "a.ini")
            second = os.path.join(tmp, "b.ini")
            with open(first, "w", encoding="utf-8") as f:
                f.write("[server]\ncommand = first\n")
            with open(second, "w", encoding="utf-8") as f:
                f.write("[server]\ncommand = second\n")
            with patch.object(
                llama_tray, "_config_candidates", return_value=[first, second]
            ):
                config = llama_tray._load_config()
        self.assertEqual(config["command"], "first")

    def test_config_candidates_prefer_env_override(self):
        with patch.dict(os.environ, {"LLAMA_TRAY_CONFIG": "custom.ini"}):
            candidates = llama_tray._config_candidates()
        self.assertEqual(candidates[0], "custom.ini")
        self.assertTrue(
            any(
                c.endswith(os.path.join("llama-tray", "llama-tray.ini"))
                for c in candidates
            )
        )

    def test_split_command_posix(self):
        with patch.object(llama_tray, "IS_WINDOWS", False):
            self.assertEqual(
                llama_tray.split_command('llama-server -m "/my model.gguf"'),
                ["llama-server", "-m", "/my model.gguf"],
            )

    def test_split_command_windows_keeps_backslashes(self):
        with patch.object(llama_tray, "IS_WINDOWS", True):
            self.assertEqual(
                llama_tray.split_command(
                    r"C:\llama\llama-server.exe -m C:\llama\model.gguf"
                ),
                [r"C:\llama\llama-server.exe", "-m", r"C:\llama\model.gguf"],
            )

    def test_split_command_windows_strips_quotes(self):
        with patch.object(llama_tray, "IS_WINDOWS", True):
            self.assertEqual(
                llama_tray.split_command(
                    r'"C:\Program Files\llama-server.exe" -m m.gguf'
                ),
                [r"C:\Program Files\llama-server.exe", "-m", "m.gguf"],
            )


# ------------------------------------------------------------------ ProcessServer
class TestProcessServer(unittest.TestCase):
    def test_start_launches_configured_command(self):
        with (
            patch.object(llama_tray, "server_running", return_value=False),
            patch.object(llama_tray, "SERVER_COMMAND", "llama-server -m m.gguf"),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os, "makedirs"),
            patch("builtins.open", MagicMock()),
            patch.object(llama_tray.subprocess, "Popen") as popen,
            patch.object(llama_tray.time, "monotonic", return_value=42.0),
        ):
            server = llama_tray.ProcessServer()
            server.start()
        popen.assert_called_once()
        self.assertEqual(popen.call_args[0][0], ["llama-server", "-m", "m.gguf"])
        self.assertEqual(
            popen.call_args[1]["stderr"], llama_tray.subprocess.STDOUT
        )
        self.assertEqual(server.started_mono, 42.0)

    def test_start_expands_tilde_mid_command(self):
        # '~' must be expanded even when it is not at the start of the
        # command string (e.g. after '--model '), which whole-string
        # os.path.expanduser() would miss.
        with (
            patch.object(llama_tray, "server_running", return_value=False),
            patch.object(
                llama_tray, "SERVER_COMMAND", "llama-server --model ~/models/m.gguf"
            ),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os, "makedirs"),
            patch("builtins.open", MagicMock()),
            patch.object(llama_tray.subprocess, "Popen") as popen,
            patch.dict(os.environ, {"HOME": "/home/testuser"}),
        ):
            server = llama_tray.ProcessServer()
            server.start()
        self.assertEqual(
            popen.call_args[0][0],
            ["llama-server", "--model", "/home/testuser/models/m.gguf"],
        )

    def test_start_does_nothing_without_command(self):
        with (
            patch.object(llama_tray, "server_running", return_value=False),
            patch.object(llama_tray, "SERVER_COMMAND", ""),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            server = llama_tray.ProcessServer()
            server.start()
        popen.assert_not_called()
        self.assertIsNone(server.started_mono)

    def test_start_does_nothing_when_already_running(self):
        with (
            patch.object(llama_tray, "server_running", return_value=True),
            patch.object(llama_tray.subprocess, "Popen") as popen,
        ):
            llama_tray.ProcessServer().start()
        popen.assert_not_called()

    def test_start_handles_missing_binary(self):
        with (
            patch.object(llama_tray, "server_running", return_value=False),
            patch.object(llama_tray, "SERVER_COMMAND", "no-such-binary"),
            patch.object(llama_tray, "LOG_FILE", "llama-server.log"),
            patch.object(llama_tray.os, "makedirs"),
            patch("builtins.open", MagicMock()),
            patch.object(
                llama_tray.subprocess, "Popen", side_effect=OSError("nope")
            ),
        ):
            server = llama_tray.ProcessServer()
            server.start()
        self.assertIsNone(server.process)
        self.assertIsNone(server.started_mono)

    def test_stop_terminates_process_on_linux(self):
        with patch.object(llama_tray, "IS_WINDOWS", False):
            server = llama_tray.ProcessServer()
            proc = MagicMock()
            proc.poll.return_value = None
            server.process = proc
            server.started_mono = 100.0
            server.stop()
        proc.terminate.assert_called_once()
        self.assertIsNone(server.process)
        self.assertIsNone(server.started_mono)

    def test_stop_kills_process_tree_on_windows(self):
        with (
            patch.object(llama_tray, "IS_WINDOWS", True),
            patch.object(llama_tray.subprocess, "run") as run,
        ):
            server = llama_tray.ProcessServer()
            server.process = MagicMock(pid=1234)
            server.process.poll.return_value = None
            server.started_mono = 100.0
            server.stop()
        run.assert_called_once_with(
            ["taskkill", "/PID", "1234", "/T", "/F"],
            check=False,
            capture_output=True,
        )

    def test_stop_does_nothing_when_not_started(self):
        with patch.object(llama_tray.subprocess, "run") as run:
            llama_tray.ProcessServer().stop()
        run.assert_not_called()

    def test_uptime_s_computes_elapsed(self):
        with patch.object(llama_tray.time, "monotonic", return_value=105.0):
            server = llama_tray.ProcessServer()
            server.process = MagicMock()
            server.process.poll.return_value = None
            server.started_mono = 100.0
            uptime = server.uptime_s()
        assert uptime is not None
        self.assertAlmostEqual(uptime, 5.0)

    def test_uptime_none_when_not_started(self):
        self.assertIsNone(llama_tray.ProcessServer().uptime_s())

    def test_uptime_forgets_exited_process(self):
        with patch.object(llama_tray.time, "monotonic", return_value=105.0):
            server = llama_tray.ProcessServer()
            server.process = MagicMock()
            server.process.poll.return_value = 0
            server.started_mono = 100.0
            self.assertIsNone(server.uptime_s())
        self.assertIsNone(server.process)


# ------------------------------------------------------------------ LlamaTray
class TestLlamaTray(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = get_app()

    def _make_tray(self, running=False):
        """Create a LlamaTray with a mocked server check.

        QApplication is mocked because Qt allows only one instance per
        process and LlamaTray.__init__ creates one itself. The initial
        async poll is awaited inside the patch context so the mocked
        functions are the ones the worker thread calls.
        """
        with (
            patch.object(
                llama_tray, "check_server", return_value=(running, False)
            ),
            patch.object(llama_tray, "fetch_model_info", return_value=None),
            patch.object(llama_tray, "fetch_kv_usage", return_value=None),
            patch.object(llama_tray, "QApplication", return_value=get_app()),
        ):
            tray = llama_tray.LlamaTray()
            tray.timer.stop()  # stop polling during tests
            self._wait_for_poll(tray)
        return tray

    def _wait_for_poll(self, tray, timeout=5.0):
        """Spin the event loop until an async poll has been applied."""
        deadline = time.monotonic() + timeout
        while tray._poll_in_flight and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.app.processEvents()
        self.assertFalse(tray._poll_in_flight)

    def test_initial_state_stopped(self):
        tray = self._make_tray(running=False)
        self.assertFalse(tray.running)
        self.assertEqual(tray.action_toggle.text(), "Start server")

    def test_initial_state_running(self):
        tray = self._make_tray(running=True)
        self.assertTrue(tray.running)
        self.assertEqual(tray.action_toggle.text(), "Stop server")

    def test_refresh_status_updates_when_state_changes(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(llama_tray, "check_server", return_value=(True, False)),
            patch.object(llama_tray, "fetch_model_info", return_value=None),
            patch.object(llama_tray, "fetch_kv_usage", return_value=None),
        ):
            tray.refresh_status()
            self._wait_for_poll(tray)
        self.assertTrue(tray.running)
        self.assertEqual(tray.action_toggle.text(), "Stop server")
        self.assertEqual(tray.icon.toolTip(), "llama-server: running")

    def test_refresh_status_keeps_state_when_unchanged(self):
        tray = self._make_tray(running=False)
        with patch.object(
            llama_tray, "check_server", return_value=(False, False)
        ):
            tray.refresh_status()
            self._wait_for_poll(tray)
        self.assertFalse(tray.running)

    def test_tooltip_shows_busy_state(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(llama_tray, "check_server", return_value=(True, True)),
            patch.object(llama_tray, "fetch_model_info") as fetch,
            patch.object(llama_tray, "fetch_kv_usage", return_value=None),
        ):
            tray.refresh_status()
            self._wait_for_poll(tray)
        self.assertEqual(tray.icon.toolTip(), "llama-server: running, responding…")
        fetch.assert_called_once()

    def test_tooltip_shows_kv_usage_without_model(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(llama_tray, "check_server", return_value=(True, False)),
            patch.object(
                llama_tray,
                "fetch_model_info",
                return_value={"name": "Qwen3-14B.gguf", "n_ctx": 32768},
            ),
            patch.object(llama_tray, "fetch_kv_usage", return_value=0.78),
        ):
            tray.refresh_status()
            self._wait_for_poll(tray)
        self.assertEqual(
            tray.icon.toolTip(),
            "llama-server: running · Context 78%",
        )

    def test_info_rows_hidden_when_stopped(self):
        tray = self._make_tray(running=False)
        self.assertFalse(tray.action_model.isVisible())
        self.assertFalse(tray.action_context.isVisible())
        self.assertFalse(tray.action_uptime.isVisible())

    def test_info_rows_shown_when_running(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(llama_tray, "check_server", return_value=(True, False)),
            patch.object(
                llama_tray,
                "fetch_model_info",
                return_value={"name": "Qwen3-14B.gguf", "n_ctx": 32768},
            ),
            patch.object(tray.server, "uptime_s", return_value=120.0),
            patch.object(llama_tray, "fetch_kv_usage", return_value=None),
        ):
            tray.refresh_status()
            self._wait_for_poll(tray)
        self.assertTrue(tray.action_model.isVisible())
        self.assertEqual(tray.action_model.text(), "Model: Qwen3-14B.gguf")
        self.assertEqual(tray.action_context.text(), "Context: 32768 tok")
        self.assertEqual(tray.action_uptime.text(), "Uptime: 2 min")

    def test_menu_contains_expected_actions(self):
        tray = self._make_tray(running=False)
        texts = [a.text() for a in tray.menu.actions() if a.text()]
        self.assertEqual(
            texts,
            [
                "Start server",
                "Open chat",
                "Open logs",
                "Quit",
            ],
        )

    def test_open_logs_method_delegates(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(llama_tray, "open_logs", return_value=None) as open_logs,
            patch.object(llama_tray.QMessageBox, "warning") as warning,
        ):
            tray.open_logs()
        open_logs.assert_called_once()
        warning.assert_not_called()

    def test_open_logs_shows_error_on_failure(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(
                llama_tray, "open_logs", return_value="No terminal emulator found"
            ),
            patch.object(llama_tray.QMessageBox, "warning") as warning,
        ):
            tray.open_logs()
        warning.assert_called_once()
        self.assertIn("No terminal emulator found", warning.call_args[0][2])

    def test_toggle_starts_when_stopped(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(tray.server, "start") as start,
            patch.object(llama_tray.QTimer, "singleShot"),
        ):
            tray.toggle_server()
        start.assert_called_once()

    def test_toggle_stops_when_running(self):
        tray = self._make_tray(running=True)
        with (
            patch.object(tray.server, "stop") as stop,
            patch.object(llama_tray.QTimer, "singleShot"),
        ):
            tray.toggle_server()
        stop.assert_called_once()

    def test_open_chat_opens_url_in_default_browser(self):
        tray = self._make_tray(running=False)
        with patch.object(llama_tray.webbrowser, "open") as browser_open:
            tray.open_chat()
        browser_open.assert_called_once_with(llama_tray.SERVER_URL)

    def test_quit_stops_server(self):
        tray = self._make_tray(running=False)
        with (
            patch.object(tray.server, "stop") as stop,
            patch.object(tray.app, "quit"),
        ):
            tray.quit()
        stop.assert_called_once()

    def test_on_activated_trigger_opens_chat(self):
        tray = self._make_tray(running=False)
        with patch.object(tray, "open_chat") as open_chat:
            tray.on_activated(
                llama_tray.QSystemTrayIcon.ActivationReason.Trigger
            )
        open_chat.assert_called_once()

    def test_on_activated_other_reason_does_not_open_chat(self):
        tray = self._make_tray(running=False)
        with patch.object(tray, "open_chat") as open_chat:
            tray.on_activated(
                llama_tray.QSystemTrayIcon.ActivationReason.Context
            )
        open_chat.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
