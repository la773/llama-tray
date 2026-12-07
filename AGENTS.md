# AGENTS.md

Guidance for coding agents working in this repository.

## Project overview

PySide6 system tray app (`llama_tray.py`) that monitors a llama-server
instance and can start/stop it. Server control is unified across
platforms: the app starts the command configured in `llama-tray.ini` (or
`LLAMA_SERVER_CMD`) as a child process, appends its output to a log file,
and stops it by terminating the tracked process (`taskkill /T` on Windows,
`terminate()` elsewhere). Tagged releases are built by `.github/workflows/release.yml` (PyInstaller:
Windows `.exe` + Linux binary, each also packaged as a zip bundle with the
README, a ready-to-edit `llama-tray.ini` (with `command` commented out —
the app then shows its "No server command configured" hint instead of
launching a bogus command), and autostart helpers from `packaging/` —
`llama-tray.desktop` on Linux, `enable-autostart.bat`/
`disable-autostart.bat` on Windows; the zips are flat, so the helpers
sit next to the binary);
`.github/workflows/build-windows.yml` offers
a manual on-demand Windows build (`workflow_dispatch`). Unit tests live in
`test_llama_tray.py` and cover both platform branches.

## Documentation

- **After changing project files, always update the documentation files
  (`README.md`, `AGENTS.md`) in the same change** — new features, changed
  behavior, new endpoints, or new requirements must be reflected there.

## Language conventions

- **All code comments, docstrings, documentation, and user-facing UI
  strings must be in English.**

## Running tests

```bash
python3 -m unittest -v
```

- Use `unittest` (stdlib), not pytest — pytest is not installed.
- Tests run headless: `QT_QPA_PLATFORM=offscreen` is set in the test module
  before QApplication creation.
- Only one QApplication per process: `get_app()` in the test module creates
  it once; `LlamaTray.QApplication` is mocked in tray tests.
- Mock all external effects: HTTP (`http.client`), `subprocess`,
  `QTimer.singleShot`. Tests must not start services or make real requests.

## Linting

- Ruff is used (config-free, default rules). Watch out for:
  - import sorting (isort): stdlib → third-party (`PySide6`) → first-party
    (`llama_tray`)
  - prefer parenthesized multi-context `with (...)` over nested `with`
- Ruff binary location (if not on PATH): `~/.pi-lens/pip-tools/bin/ruff`
- Basic formatting (charset, line endings, indentation) is defined in
  `.editorconfig`; keep it consistent when touching files.

## Architecture notes

- Configuration comes from `llama-tray.ini` (`[server]` section: `command`,
  `url`, `log`), searched at `$LLAMA_TRAY_CONFIG`, the app directory, and
  the user config dir (`~/.config/llama-tray`, `%APPDATA%\llama-tray`);
  env vars `LLAMA_SERVER_CMD`/`LLAMA_SERVER_URL`/`LLAMA_LOG_FILE` override
  it. `SERVER_URL`/`HEALTH_URL`/`SERVER_COMMAND`/`LOG_FILE` are resolved at
  import time; tests patch module attributes (e.g. `llama_tray.HEALTH_URL`)
  rather than environment variables.
- Status polling: `QTimer` → `refresh_status()`, which hands the blocking
  HTTP checks (`check_server()`, `/metrics`, `/props`) to a `_PollWorker`
  (`QRunnable` on the global `QThreadPool`) so a slow or unreachable server
  can never freeze the tray menu. Results come back via a queued signal to
  `_apply_status()` on the GUI thread; an `_poll_in_flight` guard skips
  overlapping polls. The worker reference is kept on the tray because the
  pool owns only the C++ runnable — dropping the Python wrapper would
  garbage-collect its signals QObject mid-poll. `server_running()` is a
  thin wrapper around `check_server()` for the synchronous callers.
- Extra info sources: `/props` (model name, `n_ctx` from
  `default_generation_settings` — not top-level; fetched once per start),
  `/metrics` (`llama_kv_self_usage_ratio`, every poll). Uptime is measured
  from the moment the app started the server (`ProcessServer.started_mono`,
  a monotonic timestamp — locale-independent).
- Icon states: green = running, red = stopped (`make_icon`); text uses a
  dark shade of the circle color (`COLOR_RUNNING_TEXT`/`COLOR_STOPPED_TEXT`)
  for readable contrast. The "AI" glyphs use a fixed pixel size
  (`ICON_FONT_PX`) so they stay legible when the tray icon is scaled down.
  The baseline is positioned manually (cap-height centering via
  `QFontMetricsF`) because `AlignCenter` centers the full line box and
  "AI" has no descenders, which would push the ink below center.
- CI: `.github/workflows/test.yml` runs `ruff check .` and
  `python3 -m unittest -v` on push/PR (GitHub Actions, Python 3.12).
- Menu info rows (model/context/uptime) are disabled `QAction`s, visible
  only while the server runs; tooltip is built in `_tooltip()`. The menu
  font is bumped 2pt above the system default so it stays readable (Windows
  tray menus render smaller than KDE's).
- "Open logs" live-tails `LOG_FILE` in a terminal: `tail -n 50 -f` in
  the first available terminal emulator on Linux (konsole,
  gnome-terminal, xfce4-terminal, kitty, alacritty, xterm,
  `x-terminal-emulator` — each with its own command syntax),
  `Get-Content -Wait` in `wt`/PowerShell on Windows (`open_logs()`
  dispatches on `IS_WINDOWS`). `open_logs()` returns `None` on success
  or an error message; `LlamaTray.open_logs` shows it in a `QMessageBox`
  so failures (missing log file, no terminal) are never silent. The
  terminal is launched with `LD_LIBRARY_PATH` stripped (`_terminal_env()`):
  a frozen PyInstaller app points it at the bundle dir, and terminals
  inheriting it would load the bundled older `libstdc++` and crash with
  symbol lookup errors (e.g. konsole + `libKF6Codecs`).
- Platform layer: `IS_WINDOWS` selects the log viewer, the icon font
  (`FONT_FAMILY`), and the stop mechanism (`taskkill /T` vs. `terminate()`).
  "Quit" always stops the server, since the app owns the process on both
  platforms.
- `ProcessServer` starts the configured command with `subprocess.Popen`
  (output appended to `LOG_FILE`, `stderr` merged), tracks the PID for
  stopping, and measures uptime from the app start. A server already
  running externally keeps showing as running, but the app cannot stop it.
  `split_command()` parses the command line (shlex on Linux; quote-aware
  whitespace split on Windows so backslashes in paths survive). The command
  string goes through `os.path.expandvars` first, then `os.path.expanduser`
  is applied **per token** — `expanduser` only expands a leading `~`, and
  the command may contain `~` mid-line (e.g. after `--model `).
- Packaging: `pyproject.toml` declares the single dependency (`PySide6`),
  `requires-python >= 3.10`, and the `llama-tray` entry point
  (`llama_tray:main`, a thin wrapper around `LlamaTray().run()`); bump its
  `version` when tagging a release. The PyInstaller workflows build
  `llama_tray.py` directly and ignore `pyproject.toml`.
- Releases: pushing a `v*` tag triggers `.github/workflows/release.yml`,
  which builds `llama-tray.exe` and `llama-tray` and attaches one zip
  bundle per platform (binary + README + config + autostart helpers) to
  the GitHub Release via the `gh` CLI — no raw binaries as separate
  assets.
- **Release notes are always written by hand, exactly like the previous
  releases** — never leave GitHub's auto-generated "Full Changelog" link
  as the only content. Format: `## vX.Y.Z` heading, a bold one-line
  summary, `### Added` / `### Fixed` / `### Changed` sections as
  applicable, a `### Downloads` section listing the assets per platform,
  and a footer line (`N unit tests, ruff clean, CI green.`). Update the
  release with `gh release edit vX.Y.Z --notes-file <file>` after the
  tag's workflow completes.

## Gotchas

- Creating a second `QApplication` raises a shiboken RuntimeError — always
  reuse the instance via `get_app()` or mock `QApplication`.
- `LlamaTray.__init__` starts the polling timer and performs an immediate
  status check; stop the timer in tests (`tray.timer.stop()`).
