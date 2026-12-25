# llama-tray

> [!IMPORTANT]
> **Deprecated — use [llama-tray-rs](https://github.com/la773/llama-tray-rs) instead.**
> This project has been superseded by a Rust port: a config-compatible drop-in
> replacement with additional features (transitional busy state, non-blocking
> stop, sharper multi-DPI icons, single-instance guard). Please use the Rust
> version going forward.

A system tray icon for [llama-server](https://github.com/ggml-org/llama.cpp)
(Linux and Windows, PySide6).

- 🟢 Green "AI" icon — server running
- 🔴 Red "AI" icon — server stopped
- Hover tooltip shows status details:
  - busy vs. idle (`running, responding…` while a generation is running)
  - KV-cache (context) usage in percent
- Right-click menu:
  - Model, context usage, and uptime info rows (only while running)
  - Start/stop the server (the app runs your configured command as a
    child process and terminates it on stop)
  - Open the chat in the browser
  - Open the server log (live tail in a terminal)
  - Quit (also stops the server, since the app owns the process)
- Left click also opens the chat

The same mechanism works on Linux and Windows — no systemd, no service
name. You just tell the app which command starts your server.

## Requirements

- Python 3.10+ and PySide6 (or download the release binary — see below)
- `llama-server` on your PATH, or its full path in the config
- Linux: a terminal emulator for "Open logs" — konsole,
  gnome-terminal, xfce4-terminal, kitty, alacritty, xterm, or
  `x-terminal-emulator` (the first one found is used)
- Windows: Windows Terminal (`wt`) or PowerShell for "Open logs"

## Install

Each release provides a zip bundle per platform with the binary, a
ready-to-edit config, the docs, and autostart helpers — no installer, no
Python installation, no dependencies to set up. Download the zip for
your platform from the
[latest release](https://github.com/la773/llama-tray/releases), then
follow the steps below.

### Windows

1. Download `llama-tray-windows.zip` from the latest release and extract
   it to a permanent folder (e.g. `C:\llama-tray\`). The zip contains
   `llama-tray.exe`, a ready-to-edit `llama-tray.ini`, the README, and
   the autostart helper scripts — there is no installer and nothing else
   to install.
2. Edit `llama-tray.ini` in the same folder (see
   [Configuration](#configuration)) and set `command` to the command
   that starts your server.
3. Double-click `llama-tray.exe`.
4. If Windows shows "Windows protected your PC" (SmartScreen), click
   "More info", then "Run anyway". The app is not code-signed, so this
   warning is expected.
5. A red or green "AI" icon appears in the tray near the clock;
   right-click it for the menu.

To start the app automatically at login, run `enable-autostart.bat` from
the folder — it creates a shortcut in the Windows Startup folder
(`shell:startup`) pointing at `llama-tray.exe`. `disable-autostart.bat`
removes it again.

### Linux

From a release — `llama-tray-linux.zip` contains the standalone binary,
a ready-to-edit `llama-tray.ini`, and the desktop file for autostart:

```bash
unzip llama-tray-linux.zip
chmod +x llama-tray
mkdir -p ~/.local/bin
mv llama-tray ~/.local/bin/llama-tray
llama-tray
```

Then edit the `llama-tray.ini` from the zip (see
[Configuration](#configuration)) and set `command` — move it to
`~/.config/llama-tray/llama-tray.ini`, since the binary now lives in
`~/.local/bin` on its own. A red or green "AI" icon appears in the tray.
The binary is ~100 MB — that is normal for a self-contained build.
`~/.local/bin` is on the PATH by default on most distros.

Or from source (any distro, e.g. CachyOS/Arch):

```bash
pip install .   # or: pipx install .
llama-tray
```

Autostart via the provided desktop file (from the zip) — copy it into
your autostart directory:

```bash
mkdir -p ~/.config/autostart
cp llama-tray.desktop ~/.config/autostart/
```

On KDE Plasma, autostart entries are processed by systemd's XDG autostart
generator, which resolves `Exec=` against system paths only — not
`~/.local/bin`. If your `llama-tray` binary lives in `~/.local/bin` (the
`pipx` / `pip --user` location), point the desktop file at it absolutely:

```bash
sed -i "s|^Exec=.*|Exec=$HOME/.local/bin/llama-tray|" \
    ~/.config/autostart/llama-tray.desktop
```

## Configuration

Everything lives in a single `llama-tray.ini`. The app looks for it in
this order (first existing file wins; a missing file is fine):

1. `$LLAMA_TRAY_CONFIG`
2. next to the app (the `.exe`'s directory, or the checkout's directory)
3. the user config directory:
   - Linux: `~/.config/llama-tray/llama-tray.ini`
   - Windows: `%APPDATA%\llama-tray\llama-tray.ini`

See [`packaging/llama-tray.ini`](packaging/llama-tray.ini) for a template (the release zips ship a copy of it):

```ini
[server]
command = llama-server -m ~/models/Qwen3-14B-Q8_K_M.gguf --port 8080
```

Only `command` is required — it's the command line that starts your
server, exactly as you would type it in a terminal. `~` and `$VARS` are
expanded; quotes are handled on both platforms (Windows paths with
backslashes work as-is).

| Key       | Default                                      | Description                      |
| --------- | -------------------------------------------- | -------------------------------- |
| `command` | *(empty — "Start" does nothing without it)*  | Command that starts llama-server |
| `url`     | `http://127.0.0.1:8080/`                     | Base URL of the server           |
| `log`     | `~/.local/state/llama-tray/llama-server.log` | Where server output is logged    |

On Windows the default log file is
`%LOCALAPPDATA%\llama-tray\llama-server.log`.

Environment variables override the file:

| Variable            | Overrides        |
| ------------------- | ---------------- |
| `LLAMA_SERVER_CMD`  | `command`        |
| `LLAMA_SERVER_URL`  | `url`            |
| `LLAMA_LOG_FILE`    | `log`            |
| `LLAMA_TRAY_CONFIG` | config file path |

## How it works

The server status is polled every 3 seconds in a background worker
thread, so the tray menu stays responsive even while the server is slow
to answer or unreachable:

- `GET <url>/health` — running state and busy/idle
  (503 with `"no slot available"` means busy)
- `GET <url>/metrics` — KV-cache usage (`llama_kv_self_usage_ratio`;
  older llama.cpp versions may not expose it, then it is simply omitted)
- `GET <url>/props` — model name and context size
  (`default_generation_settings.n_ctx`), fetched once after the server
  starts

"Start" launches `command` as a child process of the app, appending its
output to the log file; "Open logs" live-tails that file (`tail -f` in
the first available terminal emulator on Linux — konsole,
gnome-terminal, xfce4-terminal, kitty, alacritty, xterm, or
`x-terminal-emulator`; `Get-Content -Wait` in Windows
Terminal/PowerShell on Windows). If the log file is missing or no
terminal is found, the app shows an error dialog instead of failing
silently. "Stop" and "Quit" terminate the tracked
process (with its whole process tree on Windows). Uptime is measured
from the moment the app started the server.

If llama-server is already running when the app starts (e.g. you started
it yourself), it still shows as running — but the app didn't start it, so
it cannot stop it.

## Tests

Unit tests use the standard library only (`unittest`) — no extra dependencies:

```bash
python3 -m unittest -v
```

Qt runs headless via `QT_QPA_PLATFORM=offscreen`, so no display is required.
All external effects (HTTP, `subprocess`, timers) are mocked.

## CI and releases

- `.github/workflows/test.yml` runs `ruff check` and the unit tests on
  every push and pull request.
- `.github/workflows/build-windows.yml` builds a Windows `.exe` on demand
  (`workflow_dispatch`).
- `.github/workflows/release.yml` builds both platforms on version tags
  (`v*`) and attaches one zip bundle per platform
  (`llama-tray-windows.zip`, `llama-tray-linux.zip` with the binary,
  README, ready-to-edit config, and autostart helpers) to the GitHub
  Release.

To cut a release: bump `version` in `pyproject.toml`, then tag and push:

```bash
git tag v1.2.0 && git push origin v1.2.0
```

## Project layout

| File                                  | Purpose                                |
| ------------------------------------- | -------------------------------------- |
| `llama_tray.py`                       | The tray application (Linux + Windows) |
| `test_llama_tray.py`                  | Unit tests                             |
| `packaging/llama-tray.ini`            | Config template (shipped in zips)      |
| `packaging/llama-tray.desktop`        | Desktop entry for autostart (Linux)    |
| `packaging/enable-autostart.bat`      | Adds Startup-folder shortcut (Windows) |
| `packaging/disable-autostart.bat`     | Removes the Startup-folder shortcut    |
| `.github/workflows/test.yml`          | CI: ruff + unittest on push            |
| `.github/workflows/build-windows.yml` | CI: on-demand PyInstaller .exe build   |
| `.github/workflows/release.yml`       | CI: tagged releases (Windows + Linux)  |
| `AGENTS.md`                           | Conventions for coding agents          |
| `.editorconfig`                       | Editor formatting conventions          |
| `.gitignore`                          | Ignores build artifacts (`dist*/` etc) |
