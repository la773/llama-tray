# llama-tray

A system tray icon for [llama-server](https://github.com/ggml-org/llama.cpp)
(Linux and Windows, PySide6).

- 🟢 Green "AI" icon — server running
- 🔴 Red "AI" icon — server stopped
- Hover tooltip shows status details:
  - busy vs. idle (`running, responding…` while a generation is running)
  - KV-cache (context) usage in percent
- Right-click menu:
  - Model, context usage, and uptime info rows (only while running)
  - Start/stop the server (via `systemctl --user`)
  - Open the chat in the browser
  - Open the service logs (`journalctl -f` in a terminal)
  - Quit (on Windows this also stops the server, since the app owns it)
- Left click also opens the chat

## Requirements

- Python 3.10+
- PySide6
- A systemd **user** service named `llama-server.service`
  (mirrors the `ai-start`/`ai-stop` fish functions)
- `xdg-open` for opening the chat
- A terminal emulator (`konsole` or `x-terminal-emulator`) and `journalctl`
  for the "Open logs" menu entry

## Usage

Run from a checkout (no install needed):

```bash
pip install PySide6
python3 llama_tray.py
```

Or install it as a command:

```bash
pip install .   # or: pipx install .
llama-tray
```

Autostart via the provided desktop file:

```bash
mkdir -p ~/.local/share/applications
cp llama-tray.desktop ~/.local/share/applications/
# then add it to your desktop environment's autostart
```

## Configuration (environment variables)

| Variable           | Default                  | Description                  |
| ------------------ | ------------------------ | ---------------------------- |
| `LLAMA_SERVER_URL` | `http://127.0.0.1:8080/` | Base URL of the llama-server |
| `LLAMA_SERVICE`    | `llama-server.service`   | systemd user service name    |

The server status is polled every 3 seconds in a background worker thread,
so the tray menu stays responsive even while the server is slow to answer
or unreachable:

- `GET <SERVER_URL>/health` — running state and busy/idle
  (503 with `"no slot available"` means busy)
- `GET <SERVER_URL>/metrics` — KV-cache usage (`llama_kv_self_usage_ratio`;
  older llama.cpp versions may not expose it, then it is simply omitted)
- `GET <SERVER_URL>/props` — model name and context size
  (`default_generation_settings.n_ctx`), fetched once after the server
  starts
- `systemctl --user show -p ActiveEnterTimestampMonotonic` — service uptime,
  fetched once after the server starts

## Windows

`llama_tray.py` runs on Windows too: the platform layer starts the server via
a hidden-window VBS script instead of `systemctl`, stops it by killing the
server process (`taskkill /IM`), tails the log file in Windows
Terminal/PowerShell, and opens the chat with the default browser. "Quit"
also stops the server there, since the app owns the process.

| Variable           | Default                         | Description                                 |
| ------------------ | ------------------------------- | ------------------------------------------- |
| `LLAMA_SERVER_URL` | `http://127.0.0.1:8080/`        | Base URL of the llama-server                |
| `LLAMA_VBS`        | `C:\llama-cpp\ai-start.vbs`     | VBS script used to start the server         |
| `LLAMA_WORKDIR`    | `C:\llama-cpp`                  | Working directory of the server             |
| `LLAMA_LOG_FILE`   | `C:\llama-cpp\llama-server.log` | Server log file for "Open logs"             |
| `LLAMA_SERVER_EXE` | `llama-server.exe`              | Server process image name for "Stop server" |

A standalone `.exe` is built by `.github/workflows/build-windows.yml`
(PyInstaller, on demand via `workflow_dispatch` or on changes to
`llama_tray.py`). Download it from the workflow run's artifacts or from
the [GitHub Releases](https://github.com/la773/llama-tray/releases)
page. Running from source on Windows requires Python 3.10+ and PySide6,
same as on Linux.

## Tests

Unit tests use the standard library only (`unittest`) — no extra dependencies:

```bash
python3 -m unittest -v
```

Qt runs headless via `QT_QPA_PLATFORM=offscreen`, so no display is required.
All external effects (HTTP, `systemctl`, `xdg-open`, timers) are mocked.

## CI

GitHub Actions (`.github/workflows/test.yml`) runs `ruff check` and the unit
tests on every push and pull request.

## Project layout

| File                                  | Purpose                                |
| ------------------------------------- | -------------------------------------- |
| `llama_tray.py`                       | The tray application (Linux + Windows) |
| `test_llama_tray.py`                  | Unit tests                             |
| `llama-tray.desktop`                  | Desktop entry for autostart            |
| `.github/workflows/test.yml`          | CI: ruff + unittest on push            |
| `.github/workflows/build-windows.yml` | CI: PyInstaller .exe build             |
| `AGENTS.md`                           | Conventions for coding agents          |
| `.editorconfig`                       | Editor formatting conventions          |
| `.gitignore`                          | Ignores build artifacts (`dist*/` etc.) |
