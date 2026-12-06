#!/usr/bin/env python3
"""
Tray icon for llama-server (Linux/KDE/Wayland and Windows, PySide6).

- Green "AI" icon = server running
- Red   "AI" icon = server stopped
- Left click: open chat UI
- Right-click menu:
    * Model / context usage / uptime info (only while running)
    * Start/stop server (depending on current status)
    * Open chat
    * Open logs (journalctl -f on Linux, live tail on Windows)
    * Quit

Server control is platform-specific:
    * Linux:   systemctl --user (mirrors the ai-start/ai-stop fish
               functions); uptime from the service start timestamp.
    * Windows: ai-start.vbs hidden launcher; stops the server by
               killing its process (taskkill /IM); uptime from the
               moment the app started it. "Quit" also stops the
               server, since this app owns it.

Requires: pip install PySide6
"""

import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from urllib.parse import urlparse

from PySide6.QtCore import (
    QObject,
    QPointF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

IS_WINDOWS = sys.platform == "win32"

# ------------------------------------------------------------------ Configuration
SERVER_URL = os.environ.get("LLAMA_SERVER_URL", "http://127.0.0.1:8080/")
HEALTH_URL = SERVER_URL.rstrip("/") + "/health"

# Linux: systemd user service (mirrors the ai-start/ai-stop fish functions)
SERVICE = os.environ.get("LLAMA_SERVICE", "llama-server.service")

# Windows: hidden launcher (WScript.Shell.Run "...", 0, False) and its
# working directory; the log file is tailed by "Open logs" (only works if
# the launcher redirects its output there, e.g.
# llama-server.exe ... >> log 2>&1).
VBS_FILE = os.environ.get("LLAMA_VBS", r"C:\llama-cpp\ai-start.vbs")
WORKDIR = os.environ.get("LLAMA_WORKDIR", r"C:\llama-cpp")
LOG_FILE = os.environ.get("LLAMA_LOG_FILE", r"C:\llama-cpp\llama-server.log")
# Image name of the server process; "Stop server" kills it via taskkill /IM.
SERVER_EXE = os.environ.get("LLAMA_SERVER_EXE", "llama-server.exe")

POLL_INTERVAL_MS = 3000          # poll status every 3 s
HEALTH_TIMEOUT_S = 1.5           # HTTP request timeout

COLOR_RUNNING = "#2ecc40"        # green
COLOR_STOPPED = "#e74c3c"        # red
COLOR_RUNNING_TEXT = "#0a4515"   # dark green text, readable on COLOR_RUNNING (contrast 5.2:1)
COLOR_STOPPED_TEXT = "#2b0805"   # dark red text, readable on COLOR_STOPPED (contrast 4.8:1)

FONT_FAMILY = "Segoe UI" if IS_WINDOWS else "Sans"
ICON_FONT_PX = 40               # "AI" glyph size in px (fixed, DPI-independent)


# ------------------------------------------------------------------ Icon creation
def make_icon(running: bool) -> QIcon:
    """Create a round icon with the letters 'AI' in green or red."""
    size = 64
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    color = QColor(COLOR_RUNNING if running else COLOR_STOPPED)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(2, 2, size - 4, size - 4)

    # White text has poor contrast on both circles; use a dark shade
    # of the circle color for the text instead.
    text_color = COLOR_RUNNING_TEXT if running else COLOR_STOPPED_TEXT
    painter.setPen(QPen(text_color))
    font = QFont(FONT_FAMILY)
    font.setPixelSize(ICON_FONT_PX)
    font.setBold(True)
    painter.setFont(font)
    # AlignCenter centers the full line box (ascent + descent); "AI" has no
    # descenders, so the ink would sit below the circle's center. Place the
    # baseline so the cap-height ink block is centered instead.
    metrics = QFontMetricsF(font)
    x = (size - metrics.horizontalAdvance("AI")) / 2
    y = (size + metrics.capHeight()) / 2
    painter.drawText(QPointF(x, y), "AI")
    painter.end()

    return QIcon(pm)


# ------------------------------------------------------------------ Server checks
def check_server() -> tuple[bool, bool]:
    """Check via /health; return (running, busy).

    llama-server answers 200 {"status": "ok"} when a slot is free and
    503 {"status": "no slot available"} when all slots are busy.
    """
    parsed = urlparse(HEALTH_URL)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host:
        return False, False
    conn: http.client.HTTPConnection | None = None
    try:
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                host, parsed.port or 443, timeout=HEALTH_TIMEOUT_S
            )
        else:
            conn = http.client.HTTPConnection(
                host, parsed.port or 80, timeout=HEALTH_TIMEOUT_S
            )
        conn.request("GET", parsed.path or "/")
        resp = conn.getresponse()
        if resp.status == 200:
            return True, False
        body = resp.read()
        if resp.status == 503 and b"no slot" in body:
            return True, True
        return False, False
    except (OSError, http.client.HTTPException):
        return False, False
    finally:
        if conn is not None:
            conn.close()


def server_running() -> bool:
    """Check via /health whether llama-server is responding."""
    return check_server()[0]


def _fetch_url(url: str) -> bytes | None:
    """GET a URL and return the body, or None on any failure."""
    parsed = urlparse(url)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host:
        return None
    conn: http.client.HTTPConnection | None = None
    try:
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                host, parsed.port or 443, timeout=HEALTH_TIMEOUT_S
            )
        else:
            conn = http.client.HTTPConnection(
                host, parsed.port or 80, timeout=HEALTH_TIMEOUT_S
            )
        conn.request("GET", parsed.path or "/")
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        return resp.read()
    except (OSError, http.client.HTTPException):
        return None
    finally:
        if conn is not None:
            conn.close()


def fetch_model_info() -> dict | None:
    """Fetch model name and context size from /props, or None."""
    body = _fetch_url(SERVER_URL.rstrip("/") + "/props")
    if body is None:
        return None
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    model_path = data.get("model_path") or ""
    name = os.path.basename(model_path) if model_path else None
    # n_ctx lives in default_generation_settings, not at the top level.
    gen = data.get("default_generation_settings")
    n_ctx = gen.get("n_ctx") if isinstance(gen, dict) else None
    return {"name": name, "n_ctx": n_ctx if isinstance(n_ctx, int) else None}


def fetch_kv_usage() -> float | None:
    """KV-cache usage ratio (0..1) from /metrics, or None if unavailable."""
    body = _fetch_url(SERVER_URL.rstrip("/") + "/metrics")
    if body is None:
        return None
    for line in body.decode("utf-8", errors="replace").splitlines():
        if line.startswith("llama_kv_self_usage_ratio"):
            try:
                return float(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def format_uptime(seconds: float) -> str:
    """Format a duration in seconds for display, e.g. '2 h 15 min'."""
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min"


# ------------------------------------------------------------------ Linux server control
def service_uptime_s() -> float | None:
    """Uptime of the user service in seconds, or None if unavailable."""
    try:
        result = subprocess.run(
            [
                "systemctl", "--user", "show",
                "-p", "ActiveEnterTimestampMonotonic", "--value", SERVICE,
            ],
            check=False, capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return None
        started_mono_us = int(result.stdout.strip())
        if started_mono_us <= 0:
            return None
        return max(0.0, time.monotonic() - started_mono_us / 1_000_000)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _systemctl(*args: str) -> bool:
    """Run systemctl --user (like ai-start/ai-stop in fish)."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", *args, SERVICE],
            check=False, capture_output=True, text=True, timeout=30,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        print(f"systemctl failed: {e}", file=sys.stderr)
        return False


# ------------------------------------------------------------------ Server controllers
class SystemdServer:
    """Controls the server via systemctl --user (Linux).

    The service is managed outside this app, so "Quit" does not stop it.
    """

    owns_process = False

    def start(self) -> None:
        _systemctl("start")

    def stop(self) -> None:
        _systemctl("stop")

    def uptime_s(self) -> float | None:
        return service_uptime_s()


class VbsServer:
    """Starts/stops llama-server via ai-start.vbs (Windows).

    The VBS launcher spawns the server with WScript.Shell.Run(..., 0,
    False) and then exits immediately, so the launcher process cannot be
    used to track the server. "Stop" therefore kills the server process
    by image name (taskkill /IM), and uptime is measured from the moment
    this app started it.
    """

    owns_process = True

    def __init__(self) -> None:
        self.started_mono: float | None = None

    def start(self) -> None:
        if server_running():
            return  # already running
        vbs = os.path.expandvars(VBS_FILE)
        if not os.path.exists(vbs):
            print(f"ai-start.vbs not found: {vbs}", file=sys.stderr)
            return
        subprocess.Popen(
            ["wscript.exe", "//B", vbs],
            cwd=os.path.expandvars(WORKDIR),
        )
        self.started_mono = time.monotonic()

    def stop(self) -> None:
        # The VBS launcher has already exited, so kill the server process
        # itself by image name (together with its whole process tree).
        subprocess.run(
            ["taskkill", "/IM", SERVER_EXE, "/T", "/F"],
            check=False,
            capture_output=True,
        )
        self.started_mono = None

    def uptime_s(self) -> float | None:
        if self.started_mono is None:
            return None
        return max(0.0, time.monotonic() - self.started_mono)


def make_server_controller() -> SystemdServer | VbsServer:
    """Return the platform-appropriate server controller."""
    return VbsServer() if IS_WINDOWS else SystemdServer()


# ------------------------------------------------------------------ Open logs
def _open_logs_linux() -> None:
    """Follow the service journal in a terminal window."""
    journal = ["journalctl", "--user", "-u", SERVICE, "-f"]
    if shutil.which("konsole"):
        subprocess.Popen(["konsole", "-e", *journal])
    elif shutil.which("x-terminal-emulator"):
        subprocess.Popen(["x-terminal-emulator", "-e", " ".join(journal)])
    else:
        print("No terminal emulator found", file=sys.stderr)


def _open_logs_windows() -> None:
    """Live-tail the log file in Windows Terminal / PowerShell."""
    log_path = os.path.expandvars(LOG_FILE)
    if not os.path.exists(log_path):
        print(f"Log file not found: {log_path}", file=sys.stderr)
        return
    cmd = f"Get-Content -Path '{log_path}' -Wait -Tail 50"
    for term in ("wt", "powershell"):
        try:
            if term == "wt":
                subprocess.Popen(
                    ["wt", "powershell", "-NoExit", "-Command", cmd]
                )
            else:
                subprocess.Popen(["powershell", "-NoExit", "-Command", cmd])
            return
        except FileNotFoundError:
            continue


def open_logs() -> None:
    """Open the server log in a terminal window (platform-specific)."""
    if IS_WINDOWS:
        _open_logs_windows()
    else:
        _open_logs_linux()


# ------------------------------------------------------------------ Tray app
class _PollWorker(QRunnable):
    """Runs the blocking status fetches off the GUI thread.

    The HTTP checks use plain ``http.client`` with timeouts; on the main
    thread they would freeze the tray menu whenever the server is slow or
    unreachable. Results are delivered back via a queued signal.
    """

    class Signals(QObject):
        # running, busy, kv_usage, model info
        finished = Signal(bool, bool, object, object)

    def __init__(self, was_running: bool) -> None:
        super().__init__()
        self._was_running = was_running
        self.signals = self.Signals()

    def run(self) -> None:
        running, busy = check_server()
        kv = fetch_kv_usage() if running else None
        # Model info only changes with the server; fetch it once per start.
        info = (
            fetch_model_info() if running and not self._was_running else None
        )
        self.signals.finished.emit(running, busy, kv, info)


class LlamaTray:
    def __init__(self) -> None:
        self.app = QApplication(sys.argv)
        self.app.setQuitOnLastWindowClosed(False)

        self.running = False
        self.busy = False
        self.model_name: str | None = None
        self.n_ctx: int | None = None
        self.kv_usage: float | None = None
        self._start_mono: float | None = None  # CLOCK_MONOTONIC of server start
        self._poll_in_flight = False  # guard against overlapping polls
        self._poll_worker: _PollWorker | None = None  # keep refs alive
        self.server = make_server_controller()
        self.icon = QSystemTrayIcon(self.make_current_icon(), self.app)

        self.menu = QMenu()
        # Windows tray menus render smaller than the KDE ones; bump the
        # system font slightly so the menu stays comfortable to read.
        menu_font = self.app.font()
        if menu_font.pointSize() > 0:
            menu_font.setPointSize(menu_font.pointSize() + 2)
            self.menu.setFont(menu_font)
        self.action_model = QAction("", self.menu)
        self.action_context = QAction("", self.menu)
        self.action_uptime = QAction("", self.menu)
        for action in (self.action_model, self.action_context, self.action_uptime):
            action.setEnabled(False)
            action.setVisible(False)
            self.menu.addAction(action)
        self.menu.addSeparator()
        self.action_toggle = QAction("Start server", self.menu)
        self.action_toggle.triggered.connect(self.toggle_server)
        self.action_chat = QAction("Open chat", self.menu)
        self.action_chat.triggered.connect(self.open_chat)
        self.menu.addAction(self.action_toggle)
        self.menu.addAction(self.action_chat)
        self.action_logs = QAction("Open logs", self.menu)
        self.action_logs.triggered.connect(self.open_logs)
        self.menu.addAction(self.action_logs)
        self.menu.addSeparator()
        self.action_quit = QAction("Quit", self.menu)
        self.action_quit.triggered.connect(self.quit)
        self.menu.addAction(self.action_quit)
        self.icon.setContextMenu(self.menu)

        self.icon.activated.connect(self.on_activated)
        self.icon.show()

        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(POLL_INTERVAL_MS)
        self.refresh_status()

    def make_current_icon(self) -> QIcon:
        return make_icon(self.running)

    def refresh_status(self) -> None:
        """Kick off an async status poll; results arrive in _apply_status."""
        if self._poll_in_flight:
            return  # previous poll still running; skip to avoid pile-up
        self._poll_in_flight = True
        # Keep a Python reference: the pool owns the C++ runnable, but the
        # worker's signals QObject must not be garbage-collected mid-poll.
        self._poll_worker = _PollWorker(self.running)
        self._poll_worker.signals.finished.connect(self._apply_status)
        QThreadPool.globalInstance().start(self._poll_worker)

    def _apply_status(
        self,
        running: bool,
        busy: bool,
        kv_usage: float | None,
        info: dict | None,
    ) -> None:
        """Apply one poll result on the GUI thread."""
        self._poll_in_flight = False
        if running != self.running:
            self.running = running
            self.icon.setIcon(self.make_current_icon())
            if running:
                self._load_details(info)
            else:
                self._reset_details()
        self.busy = busy if running else False
        self.kv_usage = kv_usage if running else None
        self.icon.setToolTip(self._tooltip())
        self.action_toggle.setText(
            "Stop server" if running else "Start server"
        )
        self._update_info_rows()

    def _load_details(self, info: dict | None = None) -> None:
        """Record model info (fetched by the poll) and the server start time."""
        if info:
            self.model_name = info["name"]
            self.n_ctx = info["n_ctx"]
        uptime = self.server.uptime_s()
        self._start_mono = (
            time.monotonic() - uptime if uptime is not None else None
        )

    def _reset_details(self) -> None:
        self.model_name = None
        self.n_ctx = None
        self.kv_usage = None
        self._start_mono = None

    def _tooltip(self) -> str:
        if not self.running:
            return "llama-server: stopped"
        if self.busy:
            return "llama-server: running, responding…"
        text = "llama-server: running"
        if self.kv_usage is not None:
            text += f" · Context {self.kv_usage * 100:.0f}%"
        return text

    def _update_info_rows(self) -> None:
        info_actions = (
            self.action_model, self.action_context, self.action_uptime,
        )
        if not self.running:
            for action in info_actions:
                action.setVisible(False)
            return
        self.action_model.setText(
            f"Model: {self.model_name}" if self.model_name
            else "Model: unknown"
        )
        if self.kv_usage is not None:
            self.action_context.setText(
                f"Context: {self.kv_usage * 100:.0f}%"
            )
        elif self.n_ctx:
            self.action_context.setText(f"Context: {self.n_ctx} tok")
        else:
            self.action_context.setText("Context: unknown")
        if self._start_mono is not None:
            self.action_uptime.setText(
                "Uptime: "
                + format_uptime(time.monotonic() - self._start_mono)
            )
        else:
            self.action_uptime.setText("Uptime: unknown")
        for action in info_actions:
            action.setVisible(True)

    def toggle_server(self) -> None:
        if self.running:
            self.server.stop()
        else:
            self.server.start()
        # Re-check status immediately (with a short delay for startup)
        QTimer.singleShot(1500, self.refresh_status)

    def open_chat(self) -> None:
        # Opens the URL in the default browser (xdg-open on Linux,
        # os.startfile on Windows).
        webbrowser.open(SERVER_URL)

    def open_logs(self) -> None:
        open_logs()

    def on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Left click also opens the chat
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_chat()

    def quit(self) -> None:
        # Only stop the server if this app started it (Windows); the
        # systemd service on Linux is managed independently.
        if self.server.owns_process:
            self.server.stop()
        # Let any in-flight poll finish before the process exits.
        QThreadPool.globalInstance().waitForDone(2000)
        self.icon.hide()
        self.app.quit()

    def run(self) -> None:
        sys.exit(self.app.exec())


def main() -> None:
    """Entry point for the installed `llama-tray` command."""
    LlamaTray().run()


if __name__ == "__main__":
    main()
