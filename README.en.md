# live-task-progress

[简体中文](README.md) | English

[![tests](https://github.com/ZnO1368/live-task-progress/actions/workflows/tests.yml/badge.svg)](https://github.com/ZnO1368/live-task-progress/actions/workflows/tests.yml)

A Claude Code skill for **live progress on long-running tasks** — run any long command / download / build / install under supervision, auto-detect progress from output (percentages, N/M counters, byte ratios, speeds), estimate **ETA**, and show it on a **desktop task bar** or in the Claude Code status line; includes a **multi-connection, resumable HTTP downloader**.

> Inspired by [dsh-live-task-progress](https://github.com/HuanYuOWQ/dsh-live-task-progress) (a DeepSeek Harness plugin). This project is an independent implementation for Claude Code, not affiliated with the original author.

## What it looks like

**Desktop task bar** (`progress_widget.py`, a DSH-style single-line bar): in the Claude desktop app it automatically **docks right above the input box**, matching the input column width, and follows the app window when moved or resized (WinEvent-driven: instant while dragging, no polling lag). It is an **owned window** of the Claude window — not topmost; it moves with its host: gets covered together when another app comes forward, hides when Claude is minimized, and comes back above the input box on restore. Without a Claude window it falls back to a draggable floating card in the bottom-right corner.

Running (label, pill progress bar, stats, inline buttons):

![running](docs/screenshot-dock.png)

Paused (click 继续/Resume to continue from where it stopped):

![paused](docs/screenshot-paused.png)

Click 查看/View to expand the live log panel:

![log panel](docs/screenshot-log.png)

- **查看 / 收起** (View / Hide): expand or collapse the last 10 lines of live output (monospace)
- **暂停 / 继续** (Pause / Resume): works for every task — downloads are stopped and `.part` is kept (Resume continues from the breakpoint); plain commands are frozen in place and thawed (Windows `NtSuspendProcess`, macOS/Linux `SIGSTOP`/`SIGCONT`)
- **停止** (Stop): silently terminates the task (no console window flashes)
- Pops up automatically when a task starts; flashes `✓ done` for ~8 s after finishing, then hides. Right-click to close; buttons brighten on hover; more than 3 concurrent tasks show "+N tasks running"
- Tasks that ran ≥10 s fire a **Windows toast notification** on completion/failure; `tw.py`/`dl.py` silently make sure the bar is running (no manual `--ensure` needed)
- Dock offsets are **DPI-aware**; docked mode is fully automatic (aligned to the measured input box; dragging is ignored while docked); only the free floating card can be dragged
- **Auto light/dark theme**: samples the Claude window's background brightness and switches palettes automatically (a light Claude theme gets a light DSH-style card); force it with `TP_WIDGET_THEME=dark|light`
- **Dock width follows the input box**: the bar's left/right edges are measured from the actual input box on screen (border probe) — toggling the right-hand "environment" panel or UI layout/padding changes adapt automatically (~1 s)

**Status line** (terminal CLI version of Claude Code, below the input box):

```
██████░░░░░░ 52% 下载 model.bin · 12.3 MB/s · ETA 1:20 · 已用 0:48
✓ 编译项目 用时 2:31
⏸ ████░░░░░░ 62% model.bin — 重跑命令可继续
```

> Note: the Claude desktop client (Cowork/Code window) does **not** render `statusLine` — use the desktop task bar there. The terminal CLI supports both.

CLI view (`tw.py status`):

```
[running] 1798193699-5f8f 下载 model.bin  █████▎░░░░░░ 44%  7.0 MB / 16.0 MB  2.0 MB/s  ETA ~0:05  已用 0:04
```

## Features

| Feature | Details |
|---|---|
| Parallel download `dl.py` | HTTP Range chunked download (8 connections by default, up to 64), 3 retries per chunk; falls back to a single stream when the server has no Range support |
| Resume / pause | Killing a download = pause (`.part` + `.part.json` are kept); **re-running the same command resumes automatically** |
| SHA-256 verification | `--sha256 <hex>`; on mismatch the download fails and `.part` is kept |
| Any long command `tw.py` | Wraps any command, tails output, detects progress, estimates ETA; `stop` / `log` / `status`; pause/resume = process suspend/resume |
| Desktop task bar `progress_widget.py` | DSH-style single-line bar: label + pill progress bar + stats + inline buttons (view log / pause·resume / stop); docks above the Claude desktop input box (aligned, follows move/resize, DPI-aware, auto light/dark theme, dock width tracks the measured input box); **owned window of the Claude window** — not topmost, covered/minimized/restored together with its host; floating card fallback when no window is found; `--ensure` starts it (called automatically by `tw.py`/`dl.py`) |
| Status line `statusline.py` | Persistent progress line in the terminal CLI status bar; falls back to "model · cwd" when idle |
| Background runs | `--detach` detaches from the shell (for tasks that may exceed 10 minutes) |
| Completion notice | Works with Claude Code's `run_in_background`; the bar also fires a Windows toast for tasks ≥10 s |
| Task states | `running / done / failed / stopped / paused / stale`; `✓` flashes ~8 s after finishing (same in bar and status line) |

**Auto progress detection** (`tw.py`): output containing `62%`, `3/30 items`, `140 MB / 400 MB`, `12.3 MB/s`, `3 of 10` etc. is detected automatically to draw the bar and estimate ETA. With `--expect <seconds>` an "estimate" bar is drawn even without percentages; with nothing detectable it shows "running + elapsed".

## Requirements

- Python 3.10+ (the desktop bar uses stdlib `tkinter`, bundled with official installers); **zero third-party dependencies**
- Claude Code (the status line needs a build with `statusLine` support; the desktop client uses the task bar instead)
- Platform: tested end-to-end on `Windows` (including 125% DPI scaling); the core scripts have POSIX branches and pass the unit tests in CI on macOS/Linux, but are **not tested end-to-end** there
- Dock positioning probes the input box on screen; if an app update changes the layout beyond recognition, it falls back to default DPI-scaled offsets

## Install

### 1. Install the skill

Copy this repository into Claude Code's global skills directory:

```bash
# macOS / Linux
git clone https://github.com/ZnO1368/live-task-progress ~/.claude/skills/live-task-progress

# Windows (PowerShell)
git clone https://github.com/ZnO1368/live-task-progress "$env:USERPROFILE\.claude\skills\live-task-progress"
```

(Or download the ZIP and extract to `~/.claude/skills/live-task-progress/` — `SKILL.md` and `scripts/` must be directly inside.)

### 2. Configure the status line (optional, terminal CLI only)

Edit (or create) `~/.claude/settings.json` and add `statusLine` (**replace the paths with your own**):

```json
{
  "statusLine": {
    "type": "command",
    "command": "\"C:/path/to/python.exe\" \"C:/Users/your-user/.claude/skills/live-task-progress/scripts/statusline.py\""
  }
}
```

- Windows: use the **absolute path** to `python.exe` (find it in Git Bash with `cygpath -w "$(command -v python)"`); use `/` or escaped `\\` in JSON.
- macOS / Linux: `"command": "python3 ~/.claude/skills/live-task-progress/scripts/statusline.py"`

See [`examples/settings.statusline.example.json`](examples/settings.statusline.example.json).

### 3. Restart Claude Code

Skills and `settings.json` are loaded at **session start** — open a new session (or restart) to activate.

## Usage

### Natural language (recommended)

Just talk to Claude:

- "Download `https://example.com/model.bin` to `D:/model.bin`" → parallel download + resume + desktop task bar
- "Verify sha256 after downloading: `abc123...`"
- "Run `npm install` and show progress"
- "Batch-convert these videos and tell me how long it will take"
- "What tasks are running?" / "Pause that download" / "Resume it" / "Show the last 30 log lines"

### Manual commands

In bash, with `S=~/.claude/skills/live-task-progress/scripts`:

```bash
# download
python $S/dl.py "https://example.com/file.bin" -o "D:/file.bin" \
    [--connections 16] [--sha256 <hex>] [--overwrite] [--detach] [--label "note"]

# any long command (note the -- separator: everything after it is the command)
python $S/tw.py run --label "build" [--expect 120] [--detach] -- npm run build

# inspect / log / stop
python $S/tw.py status            # overview (--json for machines)
python $S/tw.py log <id> -n 30    # last 30 output lines
python $S/tw.py stop <id>         # stop (for downloads = pause; re-run to resume)
python $S/tw.py clean             # remove finished records older than 24h (--older <s>)

# start/check the desktop task bar
python $S/progress_widget.py --ensure
```

| Option | Meaning |
|---|---|
| `dl.py --connections N` | Parallel connections (1–64, default 8; auto single-stream for files <4 MiB or no Range) |
| `dl.py --sha256 HEX` | Verify hash on completion; failure keeps `.part` |
| `dl.py --overwrite` | Allow replacing an existing target file |
| `dl.py / tw.py --detach` | Run detached from the shell; returns the task id immediately |
| `tw.py --expect seconds` | Expected duration; draws an "estimate" bar when output has no percentages |
| `tw.py --label "text"` | Task name (shown in the bar/status line) |

## Tests

```bash
python -m unittest discover -s tests -v
```

25 unit/integration tests: progress detection, state helpers, write lock & process suspend, stale cleanup, download / resume / SHA-256 (using a local HTTP Range server, no internet needed), and the full `tw.py` CLI path (run / stop / log / pause-resume). Stdlib only. GitHub Actions runs them on Ubuntu / Windows / macOS (see [`.github/workflows/tests.yml`](.github/workflows/tests.yml)).

## Data & state

- State directory: `~/.claude/task-progress/`
  - `tasks/<id>.json` — task state (read by the bar and `tw.py status`)
  - `tasks/<id>.ctl` — pause/resume control file (`pause` / `run`, polled by the `tw.py` monitor)
  - `logs/<id>.log` — task output
  - `widget.pid` / `widget.pos` — widget process and free-card position
  - `state.lock` — cross-process write lock
- Finished records older than 7 days are auto-cleaned hourly by the bar (or `tw.py clean --older <s>`)
- Download temp files: `<output>.part` + `<output>.part.json` (handled automatically on completion or failure)
- Everything stays local; nothing is sent anywhere.
- Set `TP_STATE_DIR` to relocate the state directory; `TP_NO_WIDGET=1` disables the auto-launched bar; `TP_WIDGET_THEME=dark|light` forces the bar's theme (auto-detect by default).

## Known limitations

- **Resume** is download-only; pausing a plain command freezes the process in place (resume continues it; it cannot survive a reboot).
- Windows toasts use PowerShell; suppressed by Focus Assist / Do Not Disturb.
- Dock offsets are DPI-scaled and drag-calibratable, but the defaults are tuned to the current Claude desktop layout; app updates may require re-dragging the bar.
- No GUI menu (only inline buttons and right-click-to-close); selecting tasks and viewing logs are done via Claude or the CLI.
- `statusLine` renders in the terminal CLI only; desktop client users get the task bar.
- macOS / Linux are not tested end-to-end.
- The status-line config embeds machine-specific paths — tell users to use their own.

## License

[MIT](LICENSE)
