"""tw.py - live task watcher for arbitrary long-running commands.

Usage:
  python tw.py run --label "安装依赖" [--expect 120] [--detach] -- <command ...>
  python tw.py status [--json]
  python tw.py list [--json]
  python tw.py stop <id>
  python tw.py log <id> [-n 40]
  python tw.py clean [--older 86400]

`run` starts the command, tails its output, detects progress (percent, N/M,
bytes ratios, speeds), estimates an ETA and keeps a state file up to date:
  ~/.claude/task-progress/tasks/<id>.json   (read by the statusline + `status`)
  ~/.claude/task-progress/logs/<id>.log     (combined stdout/stderr)
With --detach the monitor survives the calling shell; returns immediately.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tp_common as C

UNIT = {"B": 1, "KiB": 1024, "KB": 1000, "MiB": 1024**2, "MB": 1000**2,
        "GiB": 1024**3, "GB": 1000**3, "TiB": 1024**4, "TB": 1000**4}

RE_PCT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")
RE_BYTES = re.compile(r"(\d+(?:\.\d+)?)\s*([KMGT]i?B|[KMGT]?B)\s*/\s*(\d+(?:\.\d+)?)\s*([KMGT]i?B|[KMGT]?B)")
RE_RATIO_U = re.compile(r"(\d+)\s*/\s*(\d+)\s*(?:items?|files?|steps?|tasks?|句|条|个|步|张|页|章)")
RE_OF = re.compile(r"(\d+)\s+of\s+(\d+)")
RE_BARE = re.compile(r"(?<![\d./])(\d{1,5})\s*/\s*(\d{1,5})(?![\d./])")
RE_SPEED = re.compile(r"(\d+(?:\.\d+)?)\s*([KMGT]i?B|[KMGT]?B)\s*/\s*s")


class Detector:
    def __init__(self) -> None:
        self.tail = ""

    def feed(self, data: bytes) -> None:
        text = data.decode("utf-8", "replace")
        self.tail = (self.tail + text)[-4096:]

    def snapshot(self) -> dict:
        tail = self.tail
        cands = []  # (pos, frac, detail)
        for m in RE_PCT.finditer(tail):
            v = float(m.group(1))
            if 0 <= v <= 100:
                cands.append((m.start(), v / 100.0, "%g%%" % v))
        for m in RE_BYTES.finditer(tail):
            u1, u2 = m.group(2), m.group(4)
            if u1 in UNIT and u2 in UNIT:
                num = float(m.group(1)) * UNIT[u1]
                den = float(m.group(3)) * UNIT[u2]
                if den > 0 and 0 <= num <= den * 1.01:
                    cands.append((m.start(), min(1.0, num / den),
                                  "%s / %s" % (m.group(1) + u1, m.group(3) + u2)))
        for rx in (RE_RATIO_U, RE_OF):
            for m in rx.finditer(tail):
                num, den = int(m.group(1)), int(m.group(2))
                if den > 0 and 0 <= num <= den:
                    cands.append((m.start(), num / den, "%d/%d" % (num, den)))
        for m in RE_BARE.finditer(tail):
            num, den = int(m.group(1)), int(m.group(2))
            if den >= 10 and 0 <= num <= den:
                cands.append((m.start(), num / den, "%d/%d" % (num, den)))
        out = {"frac": None, "detail": None, "speed": None}
        if cands:
            cands.sort(key=lambda x: x[0])
            _, frac, detail = cands[-1]
            out["frac"], out["detail"] = frac, detail
        sm = RE_SPEED.findall(tail)
        if sm:
            val, unit = sm[-1]
            if unit in UNIT:
                out["speed"] = C.fmt_rate(float(val) * UNIT[unit])
        return out


def _base_state(tid: str, label: str, expect, cmd, logp: Path) -> dict:
    return {
        "id": tid, "kind": "command", "label": label, "argv": cmd,
        "pid": None, "started_at": C.now(), "updated_at": C.now(),
        "finished_at": None, "status": "starting", "exit_code": None,
        "expect_seconds": expect, "frac": None, "speed": None,
        "eta_seconds": None, "detail": None, "log": str(logp),
    }


def _ensure_widget() -> None:
    """Make sure the desktop task bar is running (silent, idempotent)."""
    if os.environ.get("TP_NO_WIDGET") == "1":
        return
    try:
        import progress_widget
        progress_widget.ensure(quiet=True)
    except Exception:
        pass


def _monitor(tid: str, label: str, expect, cmd) -> None:
    C.ensure_dirs()
    logp = C.log_path(tid)
    state = _base_state(tid, label, expect, cmd, logp)
    C.write_json_atomic(C.task_path(tid), state)

    devnull = subprocess.DEVNULL
    child_env = os.environ.copy()
    child_env.setdefault("PYTHONIOENCODING", "utf-8")
    child_env.setdefault("PYTHONUTF8", "1")
    # never let the child allocate a visible console window (output goes to
    # the log file; needed when the monitor itself runs detached/no-console)
    child_kw = {}
    if os.name == "nt":
        child_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    with open(logp, "wb") as logf:
        try:
            proc = subprocess.Popen(cmd, stdin=devnull, stdout=logf,
                                    stderr=subprocess.STDOUT, env=child_env,
                                    **child_kw)
        except Exception as e:
            logf.write(("failed to start: %r\n" % (e,)).encode("utf-8", "replace"))
            state.update(status="failed", exit_code=-1, finished_at=C.now(),
                         updated_at=C.now(), detail="spawn failed")
            C.write_json_atomic(C.task_path(tid), state)
            return
        state["pid"] = proc.pid
        state["status"] = "running"
        state["updated_at"] = C.now()
        C.write_json_atomic(C.task_path(tid), state)

        det = Detector()
        lf = open(logp, "rb")
        pos = 0
        rate = None  # smoothed frac per second
        last_t, last_f = None, None
        last_write = 0.0
        suspended = False
        stop_req = False
        while True:
            chunk = lf.read()
            if chunk:
                pos += len(chunk)
                det.feed(chunk)
            snap = det.snapshot()
            now = C.now()
            # pause / resume control (written by the widget's buttons)
            ctl = ""
            try:
                cp = C.ctl_path(tid)
                if cp.exists():
                    ctl = cp.read_text(encoding="utf-8").strip()
            except Exception:
                ctl = ""
            if ctl == "stop":
                stop_req = True
            if ctl == "pause" and not suspended and proc.poll() is None:
                if C.suspend_process(proc.pid):
                    suspended = True
            elif ctl == "run" and suspended:
                if C.resume_process(proc.pid):
                    suspended = False
                    if last_f is not None:
                        last_t = now  # re-anchor rate measurement
            state["status"] = "paused" if suspended else "running"
            frac = snap["frac"]
            if frac is not None:
                if last_f is None:
                    last_t, last_f = now, frac
                elif frac > last_f:
                    # anchor on frac changes only: avoids under-measuring dt
                    if now > last_t:
                        inst = (frac - last_f) / (now - last_t)
                        rate = inst if rate is None else (0.7 * rate + 0.3 * inst)
                    last_t, last_f = now, frac
                elif frac < last_f:
                    rate = None
                    last_t, last_f = now, frac
            state["updated_at"] = now
            state["frac"] = frac
            state["detail"] = snap["detail"]
            state["speed"] = snap["speed"]
            elapsed = now - state["started_at"]
            eta = None
            if frac is not None:
                if rate and rate > 0:
                    eta = max(0.0, (1.0 - frac) / rate)
                elif frac > 0 and elapsed > 1:
                    avg = frac / elapsed
                    if avg > 0:
                        eta = max(0.0, (1.0 - frac) / avg)
            elif expect is not None:
                eta = max(0.0, expect - elapsed)
            state["eta_seconds"] = eta
            rc = proc.poll()
            if rc is not None:
                # pick up any last output
                rest = lf.read()
                if rest:
                    det.feed(rest)
                    snap = det.snapshot()
                    if snap["frac"] is not None:
                        state["frac"] = snap["frac"]
                        state["detail"] = snap["detail"]
                lf.close()
                prev = C.read_json(C.task_path(tid)) or {}
                prev_s = prev.get("status")
                if rc == 0:
                    status = "done"
                elif stop_req or prev_s in ("stopped", "paused"):
                    status = "stopped"
                else:
                    status = "failed"
                state.update(status=status, exit_code=rc, finished_at=C.now(),
                             updated_at=C.now())
                if status == "done":
                    state["frac"] = 1.0
                    state["eta_seconds"] = 0.0
                    state["speed"] = None
                C.write_json_atomic(C.task_path(tid), state)
                try:
                    C.ctl_path(tid).unlink()
                except OSError:
                    pass
                dur = state["finished_at"] - state["started_at"]
                mark = {"done": "✓", "failed": "✗", "stopped": "■"}.get(status, "?")
                print("%s [%s] %s  (%s)" % (mark, tid, label, C.fmt_duration(dur)))
                return
            if now - last_write >= 0.5:
                C.write_json_atomic(C.task_path(tid), state)
                last_write = now
            time.sleep(0.35)


def _split_cmd(argv):
    pre, cmd = [], []
    it = iter(argv)
    for a in it:
        if a == "--":
            cmd = list(it)
            break
        pre.append(a)
    return pre, cmd


def cmd_run(argv) -> int:
    pre, cmd = _split_cmd(argv)
    ap = argparse.ArgumentParser(prog="tw.py run")
    ap.add_argument("--label", required=True)
    ap.add_argument("--expect", type=float, default=None, help="expected seconds (optional)")
    ap.add_argument("--detach", action="store_true")
    ns = ap.parse_args(pre)
    if not cmd:
        print("tw.py run: missing command after '--'", file=sys.stderr)
        return 2
    _ensure_widget()
    C.ensure_dirs()
    tid = C.new_task_id()
    if ns.detach:
        logp = C.log_path(tid)
        C.write_json_atomic(C.task_path(tid), _base_state(tid, ns.label, ns.expect, cmd, logp))
        args = [sys.executable, str(Path(__file__).resolve()), "_monitor", tid, ns.label,
                "" if ns.expect is None else str(ns.expect), "--"] + cmd
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        subprocess.Popen(args, **kw)
        print(tid)
        return 0
    print("task: %s" % tid, flush=True)
    _monitor(tid, ns.label, ns.expect, cmd)
    return 0


def cmd__monitor(argv) -> int:
    tid, label, expect_s, rest = argv[0], argv[1], argv[2], argv[3:]
    cmd = rest[1:] if rest and rest[0] == "--" else rest
    expect = float(expect_s) if expect_s else None
    _monitor(tid, label, expect, cmd)
    return 0


def _task_row(t: dict) -> str:
    now = C.now()
    status = t.get("status", "?")
    label = t.get("label", "")
    elapsed = (t.get("finished_at") or now) - t.get("started_at", now)
    frac = t.get("frac")
    parts = ["[%s]" % status, t.get("id", ""), label]
    if status == "running":
        if frac is not None:
            parts.append("%s %d%%" % (C.fmt_bar(frac), round(frac * 100)))
            d = C.brief_detail(t.get("detail"))
            if d:
                parts.append(d)
        if t.get("speed"):
            parts.append(t["speed"])
        if t.get("eta_seconds") is not None:
            parts.append("ETA ~" + C.fmt_duration(t["eta_seconds"]))
        parts.append("已用 " + C.fmt_duration(elapsed))
    else:
        parts.append("用时 " + C.fmt_duration(elapsed))
        if status not in ("stopped",) and t.get("exit_code") not in (None, 0):
            parts.append("exit=%s" % t.get("exit_code"))
    return "  ".join(str(p) for p in parts)


def cmd_status(as_json: bool) -> int:
    tasks = C.load_tasks()
    C.refresh_stale_states(tasks)
    if as_json:
        for t in tasks:
            t.pop("_path", None)
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
        return 0
    if not tasks:
        print("(no tasks)")
        return 0
    for t in tasks[:20]:
        print(_task_row(t))
    return 0


def cmd_stop(tid: str) -> int:
    p = C.task_path(tid)
    t = C.read_json(p)
    if not t:
        print("unknown task: %s" % tid, file=sys.stderr)
        return 1
    if t.get("status") not in ("running", "starting"):
        print("task %s is %s, nothing to stop" % (tid, t.get("status")))
        return 0
    pid = t.get("pid")
    if pid:
        C.kill_tree(pid)
    t["status"] = "stopped"
    t["updated_at"] = C.now()
    C.write_json_atomic(p, t)
    print("stopped %s" % tid)
    return 0


def decode_text(data: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def cmd_log(tid: str, n: int) -> int:
    p = C.log_path(tid)
    if not p.exists():
        print("no log for %s" % tid, file=sys.stderr)
        return 1
    data = decode_text(p.read_bytes()).splitlines()
    for line in data[-n:]:
        print(line)
    return 0


def cmd_clean(older: float) -> int:
    removed = C.clean_old(older)
    print("cleaned %d task(s)" % removed)
    return 0


def main() -> int:
    C.setup_io()
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    sub, rest = argv[0], argv[1:]
    if sub == "run":
        return cmd_run(rest)
    if sub == "_monitor":
        return cmd__monitor(rest)
    if sub == "status":
        return cmd_status("--json" in rest)
    if sub == "list":
        return cmd_status("--json" in rest)
    if sub == "stop":
        return cmd_stop(rest[0]) if rest else (print("usage: tw.py stop <id>") or 2)
    if sub == "log":
        if not rest:
            print("usage: tw.py log <id> [-n 40]")
            return 2
        n = 40
        if "-n" in rest:
            try:
                n = int(rest[rest.index("-n") + 1])
            except Exception:
                pass
        return cmd_log(rest[0], n)
    if sub == "clean":
        older = 86400.0
        if "--older" in rest:
            try:
                older = float(rest[rest.index("--older") + 1])
            except Exception:
                pass
        return cmd_clean(older)
    print("unknown subcommand: %s" % sub, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
