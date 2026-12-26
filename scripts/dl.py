"""dl.py - resumable parallel HTTP(S) downloader with live progress/ETA.

Usage:
  python dl.py <url> -o <output> [--connections 8] [--sha256 HEX]
               [--overwrite] [--detach] [--label TEXT]

Behavior:
  * Probes the server with `Range: bytes=0-0`.
      - 206 -> splits the file into N ranges, downloads chunks in parallel
               threads into `<output>.part`, tracks per-chunk progress in
               `<output>.part.json`. Re-running the same command resumes
               from the saved offsets (shows a paused/seeded progress).
      - 200 -> streams with a single connection (no resume).
  * Progress, speed and ETA are written to
    ~/.claude/task-progress/tasks/<id>.json (shown by the statusline and
    `tw.py status`), and printed to stdout every ~2s.
  * On completion writes `<output>` (atomic move); verifies --sha256 if given.
  * --detach spawns the download detached and returns the task id at once.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tp_common as C

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) live-task-progress/1.0"
BLOCK = 256 * 1024
MIN_PARALLEL = 4 * 1024 * 1024  # <4MiB -> single stream
MAX_CONN = 64


def _request(url: str, headers: dict | None = None, timeout: float = 30.0):
    h = {"User-Agent": UA, "Accept-Encoding": "identity"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    return urllib.request.urlopen(req, timeout=timeout)


def _parse_content_range(value: str):
    # "bytes 0-0/12345"
    m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", value or "")
    if not m:
        return None
    total = None if m.group(3) == "*" else int(m.group(3))
    return int(m.group(1)), int(m.group(2)), total


def probe(url: str) -> dict:
    """Returns {range_ok, size, etag, final_url}."""
    try:
        resp = _request(url, {"Range": "bytes=0-0"})
    except urllib.error.HTTPError as e:
        if e.code == 416:  # empty file or range not satisfiable
            return {"range_ok": False, "size": 0, "etag": None, "final_url": url}
        raise
    with resp:
        status = resp.status
        etag = resp.headers.get("ETag")
        final_url = resp.geturl()
        if status == 206:
            cr = _parse_content_range(resp.headers.get("Content-Range", ""))
            total = cr[2] if cr else None
            if total is not None:
                return {"range_ok": True, "size": total, "etag": etag, "final_url": final_url}
        cl = resp.headers.get("Content-Length")
        size = int(cl) if cl and cl.isdigit() else None
        return {"range_ok": False, "size": size, "etag": etag, "final_url": final_url}


class Ctx:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.done = 0
        self.size = None
        self.chunks = []  # [{start,end,done}]


def _worker(c: Ctx, url: str, part: Path, idx: int, max_retries: int = 3) -> None:
    chunk = c.chunks[idx]
    f = open(part, "r+b")
    try:
        for attempt in range(max_retries + 1):
            if c.stop.is_set() or chunk["done"] >= chunk["end"] - chunk["start"] + 1:
                return
            start_at = chunk["start"] + chunk["done"]
            try:
                with _request(url, {"Range": "bytes=%d-%d" % (start_at, chunk["end"])}) as resp:
                    if resp.status not in (200, 206):
                        raise RuntimeError("unexpected HTTP %s" % resp.status)
                    while not c.stop.is_set():
                        buf = resp.read(BLOCK)
                        if not buf:
                            break
                        f.seek(start_at)
                        f.write(buf)
                        n = len(buf)
                        with c.lock:
                            chunk["done"] += n
                            c.done += n
                        start_at += n
                if chunk["done"] >= chunk["end"] - chunk["start"] + 1:
                    return
                # short read -> retry
                raise RuntimeError("short read")
            except Exception as e:
                if c.stop.is_set():
                    return
                if attempt >= max_retries:
                    raise
                time.sleep(1.0 + attempt)
    finally:
        f.close()


def _single_stream(c: Ctx, url: str, part: Path, on_chunk) -> None:
    with _request(url, timeout=60) as resp, open(part, "wb") as f:
        while not c.stop.is_set():
            buf = resp.read(BLOCK)
            if not buf:
                break
            f.write(buf)
            with c.lock:
                c.done += len(buf)
            on_chunk()


def _save_state(state: dict, tid: str) -> None:
    state["updated_at"] = C.now()
    C.write_json_atomic(C.task_path(tid), state)


def _save_resume(part_json: Path, url: str, info: dict, c: Ctx, conns: int) -> None:
    with c.lock:
        data = {
            "url": url, "size": c.size, "etag": info.get("etag"),
            "connections": conns, "updated": C.now(),
            "chunks": [dict(x) for x in c.chunks],
        }
    C.write_json_atomic(part_json, data)


def download(url: str, out: Path, connections: int, sha256: str | None,
             overwrite: bool, tid: str, label: str) -> int:
    C.ensure_dirs()
    out = out.expanduser().resolve()
    if out.exists() and not overwrite:
        print("error: %s exists (use --overwrite to replace)" % out, file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    part_json = out.with_name(out.name + ".part.json")

    logp = C.log_path(tid)

    def _out(line: str) -> None:
        try:
            print(line, flush=True)
        except Exception:
            try:
                enc = getattr(sys.stdout, "encoding", None) or "utf-8"
                sys.stdout.write(line.encode(enc, "replace").decode(enc) + "\n")
                sys.stdout.flush()
            except Exception:
                pass
        try:
            logp.parent.mkdir(parents=True, exist_ok=True)
            with open(logp, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    state = {
        "id": tid, "kind": "download", "label": label or out.name,
        "url": url, "out": str(out), "pid": os.getpid(),
        "connections": connections, "sha256": sha256,
        "started_at": C.now(), "updated_at": C.now(), "finished_at": None,
        "status": "running", "exit_code": None,
        "size": None, "done": 0, "frac": None, "speed": None,
        "eta_seconds": None, "detail": None, "log": str(logp),
    }
    _save_state(state, tid)
    _out("task: %s  %s -> %s" % (tid, url, out))

    try:
        info = probe(url)
    except Exception as e:
        print("probe failed: %r" % (e,), file=sys.stderr)
        _out("probe failed: %r" % (e,))
        state.update(status="failed", exit_code=1, finished_at=C.now(),
                     detail="probe failed: %s" % str(e)[:120])
        _save_state(state, tid)
        return 1

    size = info["size"]
    range_ok = info["range_ok"]
    url = info["final_url"]
    dl_url = url
    c = Ctx()
    c.size = size
    state["size"] = size

    speed = None
    last_t, last_done = C.now(), 0
    last_print = 0.0
    last_persist = 0.0
    interrupted = False

    def report(force: bool = False):
        nonlocal speed, last_t, last_done, last_print, last_persist
        now = C.now()
        with c.lock:
            done = c.done
        dt = now - last_t
        if dt >= 0.5:
            inst = (done - last_done) / dt
            speed = inst if speed is None else 0.7 * speed + 0.3 * inst
            last_t, last_done = now, done
        frac = (done / size) if size else None
        eta = None
        if frac is not None and speed and speed > 0:
            eta = max(0.0, (size - done) / speed)
        state.update(done=done, frac=frac, speed=C.fmt_rate(speed) if speed else None,
                     eta_seconds=eta, detail=("%s / %s" % (C.fmt_bytes(done), C.fmt_bytes(size)))
                     if size else C.fmt_bytes(done))
        _save_state(state, tid)
        if force or now - last_print >= 2.0:
            last_print = now
            if frac is not None:
                _out("[%3d%%] %s  %s%s" % (
                    round(frac * 100), state["detail"],
                    state["speed"] or "-",
                    ("  ETA " + C.fmt_duration(eta)) if eta is not None else ""))
            else:
                _out("[...] %s  %s" % (state["detail"], state["speed"] or "-"))
        if now - last_persist >= 1.0 and c.chunks:
            last_persist = now
            _save_resume(part_json, dl_url, info, c, connections)

    try:
        if range_ok and size and size >= MIN_PARALLEL and connections > 1:
            n = min(connections, MAX_CONN)
            resume = C.read_json(part_json) or {}
            can_resume = (resume.get("url") == dl_url and resume.get("size") == size
                          and resume.get("etag") == info.get("etag")
                          and isinstance(resume.get("chunks"), list) and resume["chunks"])
            if can_resume:
                c.chunks = resume["chunks"]
                c.done = sum(x["done"] for x in c.chunks)
                part.parent.mkdir(parents=True, exist_ok=True)
                if not part.exists() or part.stat().st_size < size:
                    with open(part, "r+b" if part.exists() else "wb") as f:
                        f.truncate(size)
                _out("resuming: %s done" % C.fmt_bytes(c.done))
            else:
                chunk = max(size // n, 1)
                c.chunks = []
                s = 0
                while s < size:
                    e = min(s + chunk - 1, size - 1)
                    c.chunks.append({"start": s, "end": e, "done": 0})
                    s = e + 1
                with open(part, "wb") as f:
                    f.truncate(size)
            _save_resume(part_json, dl_url, info, c, connections)

            errors = []
            idx_iter = iter(range(len(c.chunks)))
            idx_lock = threading.Lock()

            def run_worker():
                while not c.stop.is_set():
                    with idx_lock:
                        try:
                            i = next(idx_iter)
                        except StopIteration:
                            return
                    try:
                        _worker(c, dl_url, part, i)
                    except Exception as e:
                        errors.append(str(e))
                        c.stop.set()
                        return

            threads = []
            while True:
                threads = [threading.Thread(target=run_worker, daemon=True)
                           for _ in range(min(n, len(c.chunks)))]
                for t in threads:
                    t.start()
                while any(t.is_alive() for t in threads):
                    report()
                    time.sleep(0.5)
                if c.stop.is_set():
                    break
                report()
                if sum(1 for x in c.chunks if x["done"] >= x["end"] - x["start"] + 1) == len(c.chunks):
                    break
                # some chunks incomplete without exception -> loop again
                if errors:
                    break
            report(force=True)
            if errors:
                raise RuntimeError("; ".join(errors[:3]))
            # chunks incomplete (stop requested)?
            incomplete = [x for x in c.chunks if x["done"] < x["end"] - x["start"] + 1]
            if incomplete:
                raise KeyboardInterrupt
        else:
            # single stream (no range support or small file)
            resume_partial = None
            if part.exists() and not range_ok:
                resume_partial = None  # cannot resume w/o ranges
            def on_chunk():
                report()
            _single_stream(c, dl_url, part, on_chunk)
            if c.stop.is_set():
                raise KeyboardInterrupt
            report(force=True)
            if size is None:
                size = c.done
    except KeyboardInterrupt:
        interrupted = True
        report(force=True)
        state.update(status="paused", exit_code=None, finished_at=None,
                     eta_seconds=None, speed=None)
        _save_state(state, tid)
        _out("paused/interrupted at %s/%s. Re-run the same command to resume."
             % (C.fmt_bytes(state["done"]), C.fmt_bytes(state["size"]) if state["size"] else "?"))
        return 130
    except Exception as e:
        if not interrupted:
            report(force=True)
            state.update(status="failed", exit_code=1, finished_at=C.now(),
                         detail="error: %s" % str(e)[:120])
            _save_state(state, tid)
            print("download failed: %r" % (e,), file=sys.stderr)
            return 1

    # verify + finalize
    if size is not None and c.done < size:
        state.update(status="failed", exit_code=1, finished_at=C.now(),
                     detail="incomplete (%s/%s)" % (C.fmt_bytes(c.done), C.fmt_bytes(size)))
        _save_state(state, tid)
        print("incomplete download", file=sys.stderr)
        return 1
    if sha256:
        h = hashlib.sha256()
        with open(part, "rb") as f:
            while True:
                b = f.read(1024 * 1024)
                if not b:
                    break
                h.update(b)
        actual = h.hexdigest()
        if actual.lower() != sha256.strip().lower():
            state.update(status="failed", exit_code=1, finished_at=C.now(),
                         detail="sha256 mismatch")
            _save_state(state, tid)
            print("sha256 mismatch: got %s, expected %s (.part kept)" % (actual, sha256),
                  file=sys.stderr)
            return 1
    os.replace(part, out)
    try:
        if part_json.exists():
            part_json.unlink()
    except Exception:
        pass
    state.update(status="done", exit_code=0, finished_at=C.now(), frac=1.0,
                 eta_seconds=0.0, speed=None, done=(size or c.done))
    _save_state(state, tid)
    _out("%s [%s] %s  (%s)" % ("✓", tid, state["label"],
                               C.fmt_duration(state["finished_at"] - state["started_at"])))
    return 0


def main() -> int:
    C.setup_io()
    argv = sys.argv[1:]
    ap = argparse.ArgumentParser(prog="dl.py")
    ap.add_argument("url")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--connections", type=int, default=8)
    ap.add_argument("--sha256", default=None)
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--detach", action="store_true")
    ap.add_argument("--label", default=None)
    ap.add_argument("--task-id", dest="task_id", default=None, help=argparse.SUPPRESS)
    ns = ap.parse_args(argv)

    if ns.detach and not ns.task_id:
        C.ensure_dirs()
        tid = C.new_task_id()
        C.write_json_atomic(C.task_path(tid), {
            "id": tid, "kind": "download", "label": ns.label or Path(ns.output).name,
            "url": ns.url, "out": str(Path(ns.output).expanduser().resolve()), "pid": None,
            "started_at": C.now(), "updated_at": C.now(), "finished_at": None,
            "status": "starting", "exit_code": None, "size": None, "done": 0,
            "frac": None, "speed": None, "eta_seconds": None, "detail": None, "log": None,
        })
        args = [sys.executable, str(Path(__file__).resolve()), ns.url, "-o", ns.output,
                "--connections", str(ns.connections), "--task-id", tid]
        if ns.overwrite:
            args.append("--overwrite")
        if ns.sha256:
            args += ["--sha256", ns.sha256]
        if ns.label:
            args += ["--label", ns.label]
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
        if os.name == "nt":
            kw["creationflags"] = 0x00000008 | 0x00000200
        else:
            kw["start_new_session"] = True
        subprocess.Popen(args, **kw)
        print(tid)
        return 0

    # make sure the desktop task bar is running (silent, idempotent)
    if os.environ.get("TP_NO_WIDGET") != "1":
        try:
            import progress_widget
            progress_widget.ensure(quiet=True)
        except Exception:
            pass

    tid = ns.task_id or C.new_task_id()
    return download(ns.url, Path(ns.output), ns.connections, ns.sha256,
                    ns.overwrite, tid, ns.label or "")


if __name__ == "__main__":
    sys.exit(main())
