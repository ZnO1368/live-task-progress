import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TW = SCRIPTS / "tw.py"


class TwCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.state = Path(self.tmp.name) / "state"
        self.env = dict(os.environ)
        self.env["TP_STATE_DIR"] = str(self.state)
        self.env["TP_NO_WIDGET"] = "1"
        self.env["PYTHONUTF8"] = "1"

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args, timeout=30):
        return subprocess.run([sys.executable, str(TW), *args], env=self.env,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)

    def _task(self, tid):
        p = self.state / "tasks" / (tid + ".json")
        for _ in range(80):
            if p.exists():
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    pass
            time.sleep(0.1)
        raise AssertionError("task state not found: %s" % tid)

    def _wait_status(self, tid, wanted, tries=80):
        st = None
        for _ in range(tries):
            st = self._task(tid)
            if st.get("status") == wanted:
                return st
            time.sleep(0.1)
        self.fail("status %r never reached, last=%r" % (wanted, st))

    def test_run_progress_done_and_log(self):
        code = ("import time\n"
                "for i in (10, 50, 100):\n"
                "    print('%d%%' % i, flush=True)\n"
                "    time.sleep(0.05)\n")
        r = self._run("run", "--label", "t-run", "--",
                      sys.executable, "-u", "-c", code)
        self.assertEqual(r.returncode, 0, r.stderr)
        first = r.stdout.strip().splitlines()[0]
        self.assertTrue(first.startswith("task:"), first)
        tid = first.split(":", 1)[1].strip()
        st = self._task(tid)
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["frac"], 1.0)
        log = (self.state / "logs" / (tid + ".log")).read_text(encoding="utf-8")
        self.assertIn("50%", log)
        rl = self._run("log", tid, "-n", "2")
        self.assertIn("100%", rl.stdout)

    def test_detach_and_stop(self):
        r = self._run("run", "--label", "t-long", "--detach", "--",
                      sys.executable, "-c", "import time; time.sleep(60)")
        self.assertEqual(r.returncode, 0, r.stderr)
        tid = r.stdout.strip().splitlines()[0].strip()
        self._wait_status(tid, "running")
        rs = self._run("stop", tid)
        self.assertEqual(rs.returncode, 0, rs.stderr)
        self._wait_status(tid, "stopped")

    def test_pause_resume_via_ctl(self):
        code = ("import time\n"
                "for i in range(1, 60):\n"
                "    print('%d%%' % (i * 2), flush=True)\n"
                "    time.sleep(0.2)\n")
        r = self._run("run", "--label", "t-pause", "--detach", "--",
                      sys.executable, "-u", "-c", code)
        self.assertEqual(r.returncode, 0, r.stderr)
        tid = r.stdout.strip().splitlines()[0].strip()
        self._wait_status(tid, "running")
        ctl = self.state / "tasks" / (tid + ".ctl")
        ctl.write_text("pause", encoding="utf-8")
        self._wait_status(tid, "paused")
        ctl.write_text("run", encoding="utf-8")
        self._wait_status(tid, "running")
        self._run("stop", tid)
        self._wait_status(tid, "stopped")


if __name__ == "__main__":
    unittest.main()
