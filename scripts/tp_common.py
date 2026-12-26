"""Shared helpers for live-task-progress (task state, pid checks, formatting)."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

STATE_DIR = Path(os.environ.get("TP_STATE_DIR") or (Path.home() / ".claude" / "task-progress"))
TASKS_DIR = STATE_DIR / "tasks"
LOGS_DIR = STATE_DIR / "logs"


def setup_io() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def ensure_dirs() -> None:
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def now() -> float:
    return time.time()


def new_task_id() -> str:
    return "%d-%s" % (int(time.time()), uuid.uuid4().hex[:4])


def read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json_unlocked(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


@contextmanager
def state_lock(timeout: float = 1.5):
    """Tiny cross-process lock file; steals locks older than 2 s."""
    lp = STATE_DIR / "state.lock"
    acquired = False
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                if time.time() - lp.stat().st_mtime > 2.0:
                    os.unlink(lp)
                    continue
            except OSError:
                continue
            if time.time() - t0 > timeout:
                break  # proceed rather than deadlock
            time.sleep(0.02)
        except OSError:
            break
    try:
        yield
    finally:
        if acquired:
            try:
                lp.unlink()
            except OSError:
                pass


def write_json_atomic(path: Path, data) -> None:
    try:
        with state_lock():
            _write_json_unlocked(path, data)
    except Exception:
        _write_json_unlocked(path, data)


def read_modify(path: Path, fn):
    """Locked read-modify-write. fn(current_dict_or_None) -> new dict (or None)."""
    with state_lock():
        new = fn(read_json(path))
        if isinstance(new, dict):
            _write_json_unlocked(path, new)
        return new


def task_path(task_id: str) -> Path:
    return TASKS_DIR / (task_id + ".json")


def log_path(task_id: str) -> Path:
    return LOGS_DIR / (task_id + ".log")


def ctl_path(task_id: str) -> Path:
    """Control file for a task: 'pause' / 'run' (monitor polls it)."""
    return TASKS_DIR / (task_id + ".ctl")


def suspend_process(pid) -> bool:
    """Freeze a process (Windows: NtSuspendProcess; POSIX: SIGSTOP)."""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_SUSPEND_RESUME = 0x0800
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
        if not h:
            return False
        try:
            return ctypes.windll.ntdll.NtSuspendProcess(h) == 0
        except Exception:
            return False
        finally:
            k32.CloseHandle(h)
    else:
        import signal

        try:
            os.kill(pid, signal.SIGSTOP)
            return True
        except OSError:
            return False


def resume_process(pid) -> bool:
    """Thaw a process frozen by suspend_process."""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_SUSPEND_RESUME = 0x0800
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
        if not h:
            return False
        try:
            return ctypes.windll.ntdll.NtResumeProcess(h) == 0
        except Exception:
            return False
        finally:
            k32.CloseHandle(h)
    else:
        import signal

        try:
            os.kill(pid, signal.SIGCONT)
            return True
        except OSError:
            return False


def clean_old(older: float = 7 * 86400) -> int:
    """Delete finished task records (+ logs, + ctl files) older than `older` s."""
    cutoff = now() - older
    removed = 0
    for t in load_tasks():
        if t.get("status") in ("running", "starting", "paused"):
            continue
        fin = t.get("finished_at") or t.get("updated_at") or 0
        if fin < cutoff:
            try:
                Path(t["_path"]).unlink()
                for extra in (log_path(t.get("id", "")), ctl_path(t.get("id", ""))):
                    try:
                        if extra.exists():
                            extra.unlink()
                    except OSError:
                        pass
                removed += 1
            except OSError:
                pass
    return removed


def pid_alive(pid) -> bool:
    """Cross-platform 'is this pid still running' without killing anything."""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        WAIT_TIMEOUT = 0x102
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
        finally:
            k32.CloseHandle(h)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def kill_tree(pid) -> None:
    """Terminate a process (and children on Windows / process group on POSIX)."""
    pid = int(pid)
    if os.name == "nt":
        import subprocess

        kw = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # never flash a console window when called from a GUI (pythonw) process
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], **kw)
    else:
        import signal

        try:
            pg = os.getpgid(pid)
            # only signal the whole group when the child lives in its own
            # group/session (detached); otherwise killpg would take down the
            # caller's group too (e.g. the test runner)
            if pg != os.getpgid(0):
                os.killpg(pg, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass


def fmt_duration(seconds) -> str:
    try:
        s = max(0, int(round(float(seconds))))
    except Exception:
        return "?"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, sec)
    return "%d:%02d" % (m, sec)


def fmt_bytes(n) -> str:
    try:
        n = float(n)
    except Exception:
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            if unit == "B":
                return "%d B" % int(n)
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "?"


def fmt_rate(bytes_per_s) -> str:
    try:
        b = float(bytes_per_s)
    except Exception:
        return "?"
    return fmt_bytes(b) + "/s"


_PCT_ONLY = re.compile(r"^\d+(?:\.\d+)?%$")


def brief_detail(detail):
    """Hide details that merely repeat the percentage already rendered."""
    if not detail:
        return None
    s = str(detail)
    return None if _PCT_ONLY.match(s) else s


BAR_CHARS = " ▏▎▍▌▋▊▉█"  # partial blocks, index scaled /8


def fmt_bar(frac, width: int = 12) -> str:
    """Unicode progress bar; frac in 0..1 (None -> striped/indeterminate)."""
    if frac is None:
        return "░" * width
    try:
        f = max(0.0, min(1.0, float(frac)))
    except Exception:
        f = 0.0
    eighths = int(round(f * width * 8))
    full, rem = divmod(eighths, 8)
    if full >= width:
        return "█" * width
    out = "█" * full + (BAR_CHARS[rem] if rem else "")
    return out.ljust(width, "░")


def load_tasks():
    """Return all task dicts, sorted by started_at descending."""
    tasks = []
    try:
        files = list(TASKS_DIR.glob("*.json"))
    except Exception:
        files = []
    for p in files:
        t = read_json(p)
        if isinstance(t, dict):
            t["_path"] = str(p)
            tasks.append(t)
    tasks.sort(key=lambda t: t.get("started_at", 0), reverse=True)
    return tasks


def refresh_stale_states(tasks) -> None:
    """Mark tasks whose tracked pid is gone but status still says running."""
    changed = False
    for t in tasks:
        if t.get("status") == "running" and t.get("pid") and not pid_alive(t["pid"]):
            # Give the runner a moment to write its own final state.
            if now() - t.get("updated_at", 0) > 3:
                t["status"] = "stale"
                t["updated_at"] = now()
                p = Path(t["_path"])
                d = {k: v for k, v in t.items() if k != "_path"}
                write_json_atomic(p, d)
                changed = True
    return changed
