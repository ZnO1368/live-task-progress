import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import tp_common as C


class StateTests(unittest.TestCase):
    def test_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.json"
            C.write_json_atomic(p, {"a": 1, "中文": "✓"})
            self.assertEqual(C.read_json(p), {"a": 1, "中文": "✓"})

    def test_read_json_missing_or_bad(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(C.read_json(Path(d) / "nope.json"))
            bad = Path(d) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertIsNone(C.read_json(bad))

    def test_fmt_duration_and_bytes(self):
        self.assertEqual(C.fmt_duration(0), "0:00")
        self.assertEqual(C.fmt_duration(75), "1:15")
        self.assertEqual(C.fmt_duration(3725), "1:02:05")
        self.assertEqual(C.fmt_bytes(0), "0 B")
        self.assertEqual(C.fmt_bytes(1536), "1.5 KB")

    def test_fmt_bar(self):
        self.assertEqual(len(C.fmt_bar(0.5, 10)), 10)
        self.assertEqual(len(C.fmt_bar(None, 10)), 10)
        self.assertEqual(C.fmt_bar(0, 10), "░" * 10)
        self.assertEqual(C.fmt_bar(1, 10), "█" * 10)

    def test_brief_detail(self):
        self.assertIsNone(C.brief_detail("25%"))
        self.assertEqual(C.brief_detail("10 MB / 20 MB"), "10 MB / 20 MB")

    def test_widget_palettes(self):
        import progress_widget as PW
        self.assertEqual(set(PW.PALETTES["dark"]), set(PW.PALETTES["light"]))
        for pal in PW.PALETTES.values():
            for k, v in pal.items():
                self.assertTrue(isinstance(v, str) and v.startswith("#"), (k, v))

    def test_pid_alive(self):
        self.assertTrue(C.pid_alive(os.getpid()))
        self.assertFalse(C.pid_alive(2 ** 30))

    def test_read_modify(self):
        import tempfile as tf
        with tf.TemporaryDirectory() as d:
            p = Path(d) / "t.json"
            C.write_json_atomic(p, {"n": 1})
            out = C.read_modify(p, lambda cur: {**cur, "n": cur["n"] + 1})
            self.assertEqual(out["n"], 2)
            self.assertEqual(C.read_json(p)["n"], 2)
            C.read_modify(p, lambda cur: None)  # no write
            self.assertEqual(C.read_json(p)["n"], 2)

    def test_suspend_resume(self):
        import subprocess
        import time as _t
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            _t.sleep(0.3)
            self.assertTrue(C.pid_alive(proc.pid))
            self.assertTrue(C.suspend_process(proc.pid))
            self.assertTrue(C.pid_alive(proc.pid))  # alive but frozen
            self.assertTrue(C.resume_process(proc.pid))
        finally:
            C.kill_tree(proc.pid)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

    def test_clean_old(self):
        import tempfile as tf
        old = (C.STATE_DIR, C.TASKS_DIR, C.LOGS_DIR)
        try:
            with tf.TemporaryDirectory(ignore_cleanup_errors=True) as d:
                C.STATE_DIR = Path(d) / "state"
                C.TASKS_DIR = C.STATE_DIR / "tasks"
                C.LOGS_DIR = C.STATE_DIR / "logs"
                C.ensure_dirs()
                now = C.now()

                def mk(tid, status, age):
                    C.write_json_atomic(C.task_path(tid), {
                        "id": tid, "label": tid, "status": status,
                        "started_at": now - age - 10,
                        "finished_at": now - age, "updated_at": now - age,
                    })
                    C.log_path(tid).write_text("x", encoding="utf-8")

                mk("old-done", "done", 10 * 86400)
                mk("old-paused", "paused", 10 * 86400)
                mk("new-done", "done", 10)
                removed = C.clean_old(7 * 86400)
                self.assertEqual(removed, 1)
                self.assertFalse(C.task_path("old-done").exists())
                self.assertFalse(C.log_path("old-done").exists())
                self.assertTrue(C.task_path("old-paused").exists())
                self.assertTrue(C.task_path("new-done").exists())
        finally:
            C.STATE_DIR, C.TASKS_DIR, C.LOGS_DIR = old


if __name__ == "__main__":
    unittest.main()
