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
    * Open logs (live tail of the server log file)
    * Quit

Server control is the same on both platforms: the app starts the
command configured in llama-tray.ini (or LLAMA_SERVER_CMD) as a child
process, appends its output to a log file ("Open logs" tails it), and
"Stop"/"Quit" terminates the tracked process. Uptime is measured from
the moment the app started the server.

Requires: pip install PySide6
"""

import configparser
import http.client
import json
import os
import re
import shlex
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
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
)

IS_WINDOWS = sys.platform == "win32"

# ------------------------------------------------------------------ Configuration
def _app_dir() -> str:
    """Directory of the running app: the exe's dir when frozen by
    PyInstaller, the module's dir when run from a checkout."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _user_config_dir() -> str:
    """Per-user config directory (platform-specific)."""
    home = os.path.expanduser("~")
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or os.path.join(
            home, "AppData", "Roaming"
        )
        return os.path.join(base, "llama-tray")
    return os.path.join(home, ".config", "llama-tray")


def _config_candidates() -> list[str]:
    """Config file locations, in order; the first existing file wins."""
    candidates = []
    env_path = os.environ.get("LLAMA_TRAY_CONFIG")
    if env_path:
        candidates.append(os.path.expandvars(env_path))
    candidates.append(os.path.join(_app_dir(), "llama-tray.ini"))
    candidates.append(os.path.join(_user_config_dir(), "llama-tray.ini"))
    return candidates


def _load_config() -> dict:
    """Read the [server] section of the first existing config file.

    A missing config file is not an error; everything has defaults.
    """
    parser = configparser.ConfigParser()
    for path in _config_candidates():
        if os.path.isfile(path):
            try:
                parser.read(path, encoding="utf-8")
            except (OSError, configparser.Error) as e:
                print(f"Cannot read config {path}: {e}", file=sys.stderr)
            break
    if not parser.has_section("server"):
        return {}
    return dict(parser["server"])


_config = _load_config()

SERVER_URL = (
    os.environ.get("LLAMA_SERVER_URL") or _config.get("url")
    or "http://127.0.0.1:8080/"
)
HEALTH_URL = SERVER_URL.rstrip("/") + "/health"

# Full command line that starts the server, e.g.
#   llama-server -m ~/models/model.gguf --port 8080
SERVER_COMMAND = (
    os.environ.get("LLAMA_SERVER_CMD") or _config.get("command") or ""
)


def _default_log_file() -> str:
    """Where the server output is logged when nothing is configured."""
    home = os.path.expanduser("~")
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(
            home, "AppData", "Local"
        )
        return os.path.join(base, "llama-tray", "llama-server.log")
    return os.path.join(
        home, ".local", "state", "llama-tray", "llama-server.log"
    )


# Server output (stdout + stderr) is appended here; "Open logs" tails it.
LOG_FILE = os.path.expandvars(
    os.environ.get("LLAMA_LOG_FILE") or _config.get("log")
    or _default_log_file()
)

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


# ------------------------------------------------------------------ Server control
# subprocess.CREATE_NO_WINDOW only exists on Windows builds of Python, so
# a static analyzer on Linux cannot see it; fall back to the constant value.
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def split_command(command: str) -> list[str]:
    """Split a server command line into an argv list.

    On Linux, shlex handles quotes and escapes. On Windows, backslashes
    in paths must survive, so shlex's posix mode (which treats the
    backslash as an escape character) is not used; instead split on
    whitespace outside quotes and strip the surrounding quotes.
    """
    if IS_WINDOWS:
        tokens = re.findall(r'"[^"]*"|\'[^\']*\'|\S+', command)
        return [
            t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'" else t
            for t in tokens
        ]
    return shlex.split(command)


class ProcessServer:
    """Starts/stops llama-server as a child process of this app.

    Same mechanism on Linux and Windows: the command comes from
    llama-tray.ini (or LLAMA_SERVER_CMD), the server's output is
    appended to LOG_FILE ("Open logs" tails it), and "Stop" terminates
    the tracked process (with its whole tree on Windows). Uptime is
    measured from the moment the app started the server; a server that
    was already running externally keeps showing as running, but this
    app cannot stop it.
    """

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.started_mono: float | None = None

    def start(self) -> None:
        if server_running():
            return  # already running (maybe started outside this app)
        # expandvars handles $VARS; expanduser is applied per token because
        # it only expands '~' at the start of a string, and the command may
        # contain '~' mid-line (e.g. after '--model ').
        argv = [
            os.path.expanduser(token)
            for token in split_command(os.path.expandvars(SERVER_COMMAND))
        ]
        if not argv:
            print(
                "No server command configured: set 'command' in "
                "llama-tray.ini or LLAMA_SERVER_CMD",
                file=sys.stderr,
            )
            return
        kwargs: dict = {}
        if IS_WINDOWS:
            # llama-server is a console app; don't flash a console window.
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        try:
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            with open(LOG_FILE, "ab") as log:
                self.process = subprocess.Popen(
                    argv, stdout=log, stderr=subprocess.STDOUT, **kwargs
                )
        except OSError as e:
            self.process = None
            print(
                f"Failed to start server (log: {LOG_FILE}): {e}",
                file=sys.stderr,
            )
            return
        self.started_mono = time.monotonic()

    def stop(self) -> None:
        proc, self.process = self.process, None
        self.started_mono = None
        if proc is None or proc.poll() is not None:
            return
        if IS_WINDOWS:
            # Kill the server together with its whole process tree.
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                check=False,
                capture_output=True,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def uptime_s(self) -> float | None:
        if self.process is not None and self.process.poll() is not None:
            # Server exited on its own; forget it.
            self.process = None
            self.started_mono = None
            return None
        if self.started_mono is None:
            return None
        return max(0.0, time.monotonic() - self.started_mono)


# ------------------------------------------------------------------ Open logs
def _tail_in_windows() -> str | None:
    """Live-tail the log in Windows Terminal, falling back to PowerShell.

    Returns ``None`` on success or an error message on failure.
    """
    cmd = f"Get-Content -Path '{LOG_FILE}' -Wait -Tail 50"
    for argv in (
        ["wt", "powershell", "-NoExit", "-Command", cmd],
        ["powershell", "-NoExit", "-Command", cmd],
    ):
        try:
            subprocess.Popen(argv)
            return None
        except FileNotFoundError:
            continue
    return "No terminal found (need Windows Terminal or PowerShell)"


def _terminal_env() -> dict[str, str]:
    """Environment for launching a terminal emulator.

    A PyInstaller-frozen app points ``LD_LIBRARY_PATH`` at its bundle
    directory so its own libraries resolve. Child processes inherit it
    and would load the bundled (older) ``libstdc++`` instead of the
    system's, which crashes system binaries like konsole with symbol
    lookup errors. Drop the variable so terminals use system libraries.
    """
    env = dict(os.environ)
    env.pop("LD_LIBRARY_PATH", None)
    return env


def _tail_in_linux() -> str | None:
    """Live-tail the log in the first available terminal emulator.

    Each emulator has its own syntax for running a command, so the
    candidates are built per terminal. Returns ``None`` on success or an
    error message on failure.
    """
    tail = ["tail", "-n", "50", "-f", LOG_FILE]
    joined = " ".join(tail)
    candidates = (
        ["konsole", "-e", *tail],
        ["gnome-terminal", "--", *tail],
        ["xfce4-terminal", "-e", joined],
        ["kitty", *tail],
        ["alacritty", "-e", *tail],
        ["xterm", "-e", *tail],
        # Debian/Ubuntu wrapper; only works for xterm-like emulators.
        ["x-terminal-emulator", "-e", joined],
    )
    for argv in candidates:
        if not shutil.which(argv[0]):
            continue
        try:
            subprocess.Popen(argv, env=_terminal_env())
            return None
        except OSError:
            continue
    return (
        "No terminal emulator found (tried konsole, gnome-terminal, "
        "xfce4-terminal, kitty, alacritty, xterm)"
    )


def open_logs() -> str | None:
    """Live-tail the server log file in a terminal window.

    Returns ``None`` on success or an error message describing why the
    tail could not be opened.
    """
    if not os.path.exists(LOG_FILE):
        return f"Log file not found: {LOG_FILE}"
    if IS_WINDOWS:
        return _tail_in_windows()
    return _tail_in_linux()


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
        self.server = ProcessServer()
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
        error = open_logs()
        if error:
            QMessageBox.warning(self.menu, "llama-tray", error)

    def on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Left click also opens the chat
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_chat()

    def quit(self) -> None:
        # The app owns the server process, so quitting stops it too.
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
