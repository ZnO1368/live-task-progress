"""statusline.py - Claude Code statusLine command for live-task-progress.

Reads the Claude Code session JSON from stdin (defensively) plus task state
files from ~/.claude/task-progress/tasks/*.json and prints the statusline:

  [██████░░░░░░ 52%] 下载 model.bin · 12.3 MB/s · ETA 1:20 · 已用 0:48
  Claude · a

When nothing is running it falls back to "<model> · <cwd basename>".
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tp_common as C

RESET = "\x1b[0m"
DIM = "\x1b[2m"
BOLD = "\x1b[1m"
GREEN = "\x1b[32m"
CYAN = "\x1b[36m"
YELLOW = "\x1b[33m"
RED = "\x1b[31m"

RECENT_DONE_WINDOW = 8.0  # seconds to flash "done/failed" after finishing


def _read_stdin() -> dict:
    try:
        if sys.stdin is None or sys.stdin.closed:
            return {}
        if sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _session_info(d: dict) -> str:
    model = ""
    try:
        m = d.get("model")
        if isinstance(m, dict):
            model = m.get("display_name") or m.get("id") or ""
        elif isinstance(m, str):
            model = m
    except Exception:
        pass
    cwd = ""
    try:
        ws = d.get("workspace") or {}
        cwd = ws.get("current_dir") or ws.get("cwd") or ""
        if not cwd:
            cwd = d.get("cwd") or ""
    except Exception:
        pass
    base = ""
    if cwd:
        try:
            base = Path(cwd).name or cwd
        except Exception:
            base = str(cwd)
    parts = [p for p in (model, base) if p]
    return DIM + " · ".join(parts) + RESET if parts else ""


def _task_line(t: dict, now: float) -> str:
    label = str(t.get("label") or t.get("id") or "task")[:28]
    status = t.get("status")
    frac = t.get("frac")
    elapsed = now - (t.get("started_at") or now)
    if status == "paused":
        bar = C.fmt_bar(frac)
        pct = (" %d%%" % round(frac * 100)) if frac is not None else ""
        return "%s⏸ %s%s %s%s — 重跑命令可继续%s" % (YELLOW, bar, pct, RESET, label, RESET)
    if status in ("running", "starting"):
        if frac is not None:
            pct = round(frac * 100)
            bar = C.fmt_bar(frac)
            bits = ["%s%s %d%%%s %s%s%s" % (GREEN, bar, pct, RESET, BOLD, label, RESET)]
            d = C.brief_detail(t.get("detail"))
            if d:
                bits.append(d)
            if t.get("speed"):
                bits.append(str(t["speed"]))
            eta = t.get("eta_seconds")
            if eta is not None:
                bits.append("ETA " + C.fmt_duration(eta))
            bits.append("已用 " + C.fmt_duration(elapsed))
            return " · ".join(bits)
        expect = t.get("expect_seconds")
        if expect:
            f = max(0.0, min(1.0, elapsed / float(expect)))
            return "%s%s 估算%s %s%s%s · 已用 %s / 约 %s" % (
                CYAN, C.fmt_bar(f), RESET, BOLD, label, RESET,
                C.fmt_duration(elapsed), C.fmt_duration(expect))
        return "%s░ 运行中%s %s%s%s · 已用 %s" % (CYAN, RESET, BOLD, label, RESET,
                                                C.fmt_duration(elapsed))
    # finished flash
    mark, color = {"done": ("✓", GREEN), "failed": ("✗", RED), "stopped": ("■", YELLOW)}.get(
        status, ("·", DIM))
    dur = (t.get("finished_at") or now) - (t.get("started_at") or now)
    extra = ""
    if status == "failed" and t.get("exit_code") not in (None, 0, -1):
        extra = " (exit=%s)" % t.get("exit_code")
    return "%s%s %s%s 用时 %s%s%s" % (color, mark, label, RESET, C.fmt_duration(dur), extra, RESET)


def main() -> int:
    C.setup_io()
    try:
        now = time.time()
        d = _read_stdin()
        tasks = C.load_tasks()
        C.refresh_stale_states(tasks)
        running = [t for t in tasks if t.get("status") in ("running", "starting", "paused")]

        lines = []
        if running:
            for t in running[:2]:
                lines.append(_task_line(t, now))
            if len(running) > 2:
                lines[-1] += DIM + "  (+%d 个任务)" % (len(running) - 2) + RESET
        else:
            recent = [t for t in tasks
                      if t.get("status") in ("done", "failed", "stopped")
                      and now - (t.get("finished_at") or 0) <= RECENT_DONE_WINDOW]
            if recent:
                lines.append(_task_line(recent[0], now))
        sess = _session_info(d)
        if sess:
            lines.append(sess)
        if not lines:
            lines.append("Claude Code")
        sys.stdout.write("\n".join(lines))
        return 0
    except Exception:
        try:
            sys.stdout.write("Claude Code")
        except Exception:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
