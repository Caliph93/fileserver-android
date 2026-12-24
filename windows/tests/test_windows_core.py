import http.client
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fileserver_pc import network
from fileserver_pc.filesystem import list_dirs, sanitize_filename
from fileserver_pc.media import download_subtitle_to_temp, get_file_ext_from_url, send_cmd
from fileserver_pc.receiver import create_server
from fileserver_pc.sender import (
    normalize_dest,
    parse_server,
    ping_phone,
    send_paths,
)


class FakePhoneHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payloads = {}
    uploads = {}

    def log_message(self, *args):
        return

    def _reply(self, code, body=b"", content_type="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/__hi__":
            self._reply(200, b"OK")
            return
        if parsed.path == "/slow.bin":
            total = 2 * 1024 * 1024
            self.send_response(200)
            self.send_header("Content-Length", str(total))
            self.end_headers()
            try:
                for _ in range(32):
                    self.wfile.write(b"x" * (64 * 1024))
                    self.wfile.flush()
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True
            return
        data = self.payloads.get(parsed.path)
        if data is not None:
            self._reply(200, data, "application/octet-stream")
            return
        self._reply(404, b"NOT_FOUND")

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/__upload__":
            query = parse_qs(parsed.query)
            length = int(self.headers.get("Content-Length", "0"))
            data = self.rfile.read(length)
            name = (query.get("name") or [""])[0]
            dest = (query.get("p") or [""])[0]
            self.uploads[name] = {"data": data, "dest": dest}
            self._reply(200, b"OK")
            return
        self._reply(405, b"METHOD_NOT_ALLOWED")


class WindowsCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_data_env = os.environ.get("FILESERVER_PC_DATA")
        cls.temp_root = tempfile.TemporaryDirectory()
        os.environ["FILESERVER_PC_DATA"] = str(Path(cls.temp_root.name) / "pcdata")
        cls.phone = ThreadingHTTPServer(("127.0.0.1", 0), FakePhoneHandler)
        cls.phone.daemon_threads = True
        cls.phone_port = cls.phone.server_address[1]
        cls.old_allowed_ports = set(network.ALLOWED_PHONE_PORTS)
        network.ALLOWED_PHONE_PORTS.add(cls.phone_port)
        cls.phone_thread = threading.Thread(target=cls.phone.serve_forever, daemon=True)
        cls.phone_thread.start()

    @classmethod
    def phone_url(cls, path):
        return f"http://127.0.0.1:{cls.phone_port}{path}"

    @classmethod
    def tearDownClass(cls):
        cls.phone.shutdown()
        cls.phone.server_close()
        network.ALLOWED_PHONE_PORTS.clear()
        network.ALLOWED_PHONE_PORTS.update(cls.old_allowed_ports)
        if cls.old_data_env is None:
            os.environ.pop("FILESERVER_PC_DATA", None)
        else:
            os.environ["FILESERVER_PC_DATA"] = cls.old_data_env
        cls.temp_root.cleanup()

    def setUp(self):
        FakePhoneHandler.payloads.clear()
        FakePhoneHandler.uploads.clear()
        self.server = create_server(0)
        self.port = self.server.server_address[1]
        self.receiver_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.receiver_thread.start()
        self.workdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.workdir.cleanup()

    def request(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_network_validation(self):
        self.assertTrue(network.remote_allowed("192.168.1.20"))
        self.assertTrue(network.remote_allowed("10.0.0.5"))
        self.assertTrue(network.remote_allowed("172.16.2.5"))
        self.assertTrue(network.remote_allowed("127.0.0.1"))
        self.assertFalse(network.remote_allowed("8.8.8.8"))
        self.assertTrue(network.url_allowed("http://192.168.1.5:8000/a.mp4"))
        self.assertTrue(network.url_allowed(self.phone_url("/a.mp4")))
        self.assertFalse(network.url_allowed("http://192.168.1.5:8001/a.mp4"))
        self.assertFalse(network.url_allowed("http://8.8.8.8:8000/a.mp4"))
        self.assertFalse(network.url_allowed("ftp://192.168.1.5:8000/a.mp4"))

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename(r"..\..\evil?.mp4"), "evil.mp4")
        self.assertEqual(sanitize_filename("CON"), "_CON")
        self.assertEqual(sanitize_filename('a<b>c:d"e/f\\g|h?i*.txt'), "ghi.txt")
        self.assertEqual(sanitize_filename(".."), "file")
        self.assertEqual(sanitize_filename("movie.  "), "movie")

    def test_ping_and_methods(self):
        self.assertEqual(self.request("GET", "/ping"), (200, b"OK"))
        self.assertEqual(self.request("GET", "/missing")[0], 404)
        self.assertEqual(self.request("POST", "/ping")[0], 405)

    def test_listdir_skips_internal_temp_dirs(self):
        root = Path(self.workdir.name)
        (root / "b_folder").mkdir()
        (root / "A_folder").mkdir()
        (root / ".~copy_hidden").mkdir()
        (root / "file.txt").write_text("x", encoding="utf-8")
        status, body = self.request("GET", "/listdir?d=" + str(root))
        self.assertEqual(status, 200)
        self.assertIn(b'"dirs": [{"label": "A_folder"', body)
        self.assertIn(b'"label": "b_folder"', body)
        self.assertNotIn(b".~copy_hidden", body)
        self.assertEqual(
            [item["label"] for item in list_dirs(str(root))],
            ["A_folder", "b_folder"],
        )

    def test_copy_job_success_conflict_force(self):
        FakePhoneHandler.payloads["/blob.bin"] = b"first-content"
        dest = self.workdir.name
        query = (
            f"/copystart?u={self.phone_url('/blob.bin')}&d={dest}"
            "&name=..%5Cevil%3F.bin"
        )
        status, body = self.request("GET", query)
        self.assertEqual(status, 200)
        token = body.decode()
        final = Path(dest) / "evil.bin"
        deadline = time.time() + 5
        state = None
        while time.time() < deadline:
            status, raw = self.request("GET", "/copystate?t=" + token)
            self.assertEqual(status, 200)
            import json
            state = json.loads(raw)
            if state["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["done"], len(b"first-content"))
        self.assertEqual(final.read_bytes(), b"first-content")
        self.assertFalse(any(p.name.startswith(".~") for p in Path(dest).iterdir()))

        status, body = self.request(
            "GET",
            f"/copystart?u={self.phone_url('/blob.bin')}&d={dest}&name=evil.bin",
        )
        self.assertEqual((status, body), (409, b"EXISTS"))

        FakePhoneHandler.payloads["/blob.bin"] = b"second-content-longer"
        status, body = self.request(
            "GET",
            f"/copystart?u={self.phone_url('/blob.bin')}&d={dest}&name=evil.bin&force=1",
        )
        self.assertEqual(status, 200)
        token = body.decode()
        deadline = time.time() + 5
        while time.time() < deadline:
            status, raw = self.request("GET", "/copystate?t=" + token)
            import json
            state = json.loads(raw)
            if state["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(state["status"], "done")
        self.assertEqual(final.read_bytes(), b"second-content-longer")

    def test_copy_cancel(self):
        dest = self.workdir.name
        status, body = self.request(
            "GET",
            f"/copystart?u={self.phone_url('/slow.bin')}&d={dest}&name=slow.bin",
        )
        self.assertEqual(status, 200)
        token = body.decode()
        time.sleep(0.08)
        status, body = self.request("GET", "/copycancel?t=" + token)
        self.assertEqual(status, 200)
        self.assertIn(body, (b"CANCELING", b"NOT_RUNNING"))
        deadline = time.time() + 5
        while time.time() < deadline:
            status, raw = self.request("GET", "/copystate?t=" + token)
            import json
            state = json.loads(raw)
            if state["status"] != "running":
                break
            time.sleep(0.05)
        self.assertIn(state["status"], ("canceled", "done"))
        if state["status"] == "canceled":
            self.assertFalse((Path(dest) / "slow.bin").exists())
        self.assertFalse(any(p.name.startswith(".~") for p in Path(dest).iterdir()))

    def test_sync_copy_and_errors(self):
        FakePhoneHandler.payloads["/sync.bin"] = b"sync-data"
        dest = self.workdir.name
        status, body = self.request(
            "GET",
            f"/copy?u={self.phone_url('/sync.bin')}&d={dest}&name=sync.bin",
        )
        self.assertEqual((status, body), (200, b"COPIED\tsync.bin"))
        self.assertEqual((Path(dest) / "sync.bin").read_bytes(), b"sync-data")
        status, body = self.request(
            "GET",
            f"/copy?u=http://127.0.0.1:1/sync.bin&d={dest}&name=sync.bin",
        )
        self.assertEqual((status, body), (400, b"BAD_URL"))
        status, body = self.request("GET", "/copystate?t=nope")
        self.assertEqual((status, body), (404, b"UNKNOWN_JOB"))

    def test_subtitle_download_keeps_extension(self):
        FakePhoneHandler.payloads["/sub.ass"] = b"subtitle"
        local = download_subtitle_to_temp(self.phone_url("/sub.ass"))
        try:
            self.assertTrue(local.endswith(".ass"))
            self.assertEqual(Path(local).read_bytes(), b"subtitle")
        finally:
            try:
                os.remove(local)
            except OSError:
                pass
        with self.assertRaises(ValueError):
            download_subtitle_to_temp(self.phone_url("/bad.exe"))

    def test_sender_upload_and_helpers(self):
        self.assertEqual(normalize_dest(r"\Folder"), "/Folder/")
        self.assertEqual(normalize_dest("/"), "/")
        self.assertEqual(parse_server("192.168.1.20"), ("192.168.1.20", 8000))
        self.assertEqual(parse_server("192.168.1.20:8000"), ("192.168.1.20", 8000))
        self.assertTrue(ping_phone("127.0.0.1", self.phone_port))
        source = Path(self.workdir.name) / "send me.txt"
        source.write_bytes(b"hello phone")
        server = f"127.0.0.1:{self.phone_port}"
        sent, failed = send_paths([str(source)], dest="/inbox", server=server)
        self.assertEqual(failed, [])
        self.assertEqual(sent, [str(source)])
        stored = FakePhoneHandler.uploads["send me.txt"]
        self.assertEqual(stored["data"], b"hello phone")
        self.assertEqual(stored["dest"], "/inbox/")
        sent, failed = send_paths(
            [str(Path(self.workdir.name) / "missing.txt")],
            server=server,
        )
        self.assertEqual(sent, [])
        self.assertEqual(len(failed), 1)

    def test_misc_helpers(self):
        self.assertEqual(get_file_ext_from_url("http://192.168.1.2:8000/a.MP3?x=1"), "mp3")
        self.assertFalse(send_cmd("volup"))


if __name__ == "__main__":
    unittest.main()
