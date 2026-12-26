import hashlib
import http.server
import re
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import tp_common as C
import dl as DL

SIZE = 5 * 1024 * 1024  # >= dl.MIN_PARALLEL (4 MiB) so the multi-chunk path is used
DATA = bytes((i * 131 + 7) % 256 for i in range(4096)) * (SIZE // 4096)
SHA = hashlib.sha256(DATA).hexdigest()
ETAG = '"test-etag"'


class RangeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _serve(self, head=False):
        start, end = 0, SIZE - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else SIZE - 1
                end = min(end, SIZE - 1)
                status = 206
        self.send_response(status)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", ETAG)
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, SIZE))
        self.end_headers()
        if head:
            return
        self.wfile.write(DATA[start:end + 1])

    def do_GET(self):
        self._serve(False)

    def do_HEAD(self):
        self._serve(True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class DlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Server(("127.0.0.1", 0), RangeHandler)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/data.bin" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        C.setup_io()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self._old = (C.STATE_DIR, C.TASKS_DIR, C.LOGS_DIR)
        C.STATE_DIR = self.dir / "state"
        C.TASKS_DIR = C.STATE_DIR / "tasks"
        C.LOGS_DIR = C.STATE_DIR / "logs"
        C.ensure_dirs()

    def tearDown(self):
        C.STATE_DIR, C.TASKS_DIR, C.LOGS_DIR = self._old
        self.tmp.cleanup()

    def test_download_full_sha_ok(self):
        out = self.dir / "out.bin"
        rc = DL.download(self.url, out, 4, SHA, False, "t-full", "test")
        self.assertEqual(rc, 0)
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), SHA)
        self.assertFalse((self.dir / "out.bin.part").exists())
        st = C.read_json(C.task_path("t-full"))
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["frac"], 1.0)
        log = (C.LOGS_DIR / "t-full.log").read_text(encoding="utf-8")
        self.assertIn("task: t-full", log)

    def test_sha_mismatch_keeps_part(self):
        out = self.dir / "out2.bin"
        rc = DL.download(self.url, out, 2, "0" * 64, False, "t-bad", "test")
        self.assertEqual(rc, 1)
        self.assertFalse(out.exists())
        self.assertTrue((self.dir / "out2.bin.part").exists())
        self.assertEqual(C.read_json(C.task_path("t-bad"))["status"], "failed")

    def test_refuses_to_overwrite(self):
        out = self.dir / "out3.bin"
        out.write_bytes(b"x")
        rc = DL.download(self.url, out, 2, None, False, "t-ow", "test")
        self.assertEqual(rc, 2)

    def test_resume_from_partial(self):
        out = self.dir / "out4.bin"
        part = self.dir / "out4.bin.part"
        pj = self.dir / "out4.bin.part.json"
        chunk = SIZE // 4
        chunks = []
        s = 0
        while s < SIZE:
            e = min(s + chunk - 1, SIZE - 1)
            chunks.append({"start": s, "end": e, "done": 0})
            s = e + 1
        half = SIZE // 2
        for ch in chunks[:2]:
            ch["done"] = ch["end"] - ch["start"] + 1
        with open(part, "wb") as f:
            f.truncate(SIZE)
            f.seek(0)
            f.write(DATA[:half])
        C.write_json_atomic(pj, {"url": self.url, "size": SIZE, "etag": ETAG,
                                 "connections": 4, "updated": 0, "chunks": chunks})
        rc = DL.download(self.url, out, 4, SHA, False, "t-resume", "test")
        self.assertEqual(rc, 0)
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), SHA)


if __name__ == "__main__":
    unittest.main()
