import json
import logging
import os
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import RECEIVER_PORT
from .filesystem import (
    CopyManager,
    list_dirs,
    list_drives,
    parent_dir,
    sanitize_filename,
    shell_quick_folders,
)
from .media import (
    ALLOWED_CMDS,
    SUB_EXTS,
    find_kmplayer,
    find_wmplayer,
    get_file_ext_from_url,
    get_last_video_url,
    play_media,
    send_cmd,
    start_subtitle_restart,
)
from .network import open_lan_url, remote_allowed, url_allowed

logger = logging.getLogger(__name__)


def _truthy(value: str) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


class ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_class):
        super().__init__(server_address, handler_class)
        self.copy_manager = CopyManager()


class ReceiverHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FileServerPC/1.0"
    sys_version = ""

    def _send_body(self, code: int, body, content_type: str = "text/plain; charset=utf-8"):
        data = body.encode("utf-8", errors="ignore") if isinstance(body, str) else bytes(body)
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if data:
            self.wfile.write(data)
        self.close_connection = True

    def _text(self, code: int, body: str):
        self._send_body(code, body)

    def _json(self, obj, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8", errors="ignore")
        self._send_body(code, body, "application/json; charset=utf-8")

    def _params(self, query: str):
        return parse_qs(query or "", keep_blank_values=True)

    def do_GET(self):
        try:
            if not remote_allowed(self.client_address[0]):
                self._text(403, "FORBIDDEN")
                return
            parsed = urlsplit(self.path)
            self._route(parsed.path, self._params(parsed.query))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logger.exception("Request failed: %s", self.path)
            try:
                self._text(500, f"INTERNAL_ERROR: {exc}")
            except Exception:
                pass

    def _route(self, path: str, params: dict):
        if path == "/ping":
            self._text(200, "OK")
            return

        if path == "/play":
            media_url = (params.get("u", [""])[0] or "").strip()
            if not url_allowed(media_url):
                self._text(400, "BAD_URL")
                return
            ok, message = play_media(media_url)
            self._text(200 if ok else 500, message)
            return

        if path == "/loadsub":
            sub_url = (params.get("u", [""])[0] or "").strip()
            if not url_allowed(sub_url):
                self._text(400, "BAD_URL")
                return
            sub_ext = get_file_ext_from_url(sub_url)
            if sub_ext not in SUB_EXTS:
                self._text(400, "BAD_SUB_EXT")
                return
            video_url = get_last_video_url()
            if not video_url:
                self._text(400, "NO_LAST_VIDEO")
                return
            km_path = find_kmplayer()
            if not km_path:
                self._text(500, "KMPlayer not found")
                return
            start_subtitle_restart(sub_url, video_url, km_path)
            self._text(200, "SUB_RESTARTED")
            return

        if path == "/cmd":
            command = (params.get("c", [""])[0] or "").strip().lower()
            if command not in ALLOWED_CMDS:
                self._text(400, "BAD_CMD")
                return
            ok = send_cmd(command)
            self._text(200 if ok else 400, "OK" if ok else "BAD_CMD")
            return

        if path == "/listdir":
            self._handle_listdir((params.get("d", [""])[0] or "").strip())
            return

        if path == "/copy":
            self._handle_sync_copy(params)
            return

        if path == "/copystart":
            self._handle_copy_start(params)
            return

        if path == "/copystate":
            token = (params.get("t", [""])[0] or "").strip()
            state = self.server.copy_manager.state(token)
            if state is None:
                self._text(404, "UNKNOWN_JOB")
                return
            self._json(state)
            return

        if path == "/copycancel":
            token = (params.get("t", [""])[0] or "").strip()
            result = self.server.copy_manager.cancel(token)
            if result is None:
                self._text(404, "UNKNOWN_JOB")
                return
            self._text(200, result)
            return

        self._text(404, "NOT_FOUND")

    def _handle_listdir(self, raw_path: str):
        shortcuts = shell_quick_folders()
        result = {"path": "", "parent": "", "dirs": [], "shortcuts": shortcuts}
        try:
            if not raw_path or raw_path in ("/", "\\"):
                result["dirs"] = list_drives()
            else:
                abs_path = os.path.abspath(raw_path)
                if not os.path.isdir(abs_path):
                    self._text(400, "NOT_A_DIR")
                    return
                result["path"] = abs_path
                result["parent"] = parent_dir(abs_path)
                result["dirs"] = list_dirs(abs_path)
            self._json(result)
        except PermissionError:
            result["path"] = raw_path
            result["error"] = "DENIED"
            self._json(result)
        except Exception as exc:
            result["path"] = raw_path
            result["error"] = f"LIST_ERROR: {exc}"
            self._json(result)

    def _prepare_copy(self, params: dict):
        src_url = (params.get("u", [""])[0] or "").strip()
        dest = (params.get("d", [""])[0] or "").strip()
        raw_name = (params.get("name", [""])[0] or "").strip()
        force = _truthy(params.get("force", ["0"])[0])
        if not url_allowed(src_url):
            return None, None, "BAD_URL"
        if not dest or not os.path.isdir(dest):
            return None, None, "DEST_NOT_DIR"
        dest = os.path.abspath(dest)
        filename = sanitize_filename(raw_name)
        final_path = os.path.join(dest, filename)
        if os.path.exists(final_path) and not force:
            return None, None, "EXISTS"
        return (src_url, dest, filename, final_path), force, None

    def _handle_sync_copy(self, params: dict):
        prepared, _, error = self._prepare_copy(params)
        if error == "BAD_URL":
            self._text(400, "BAD_URL")
            return
        if error == "DEST_NOT_DIR":
            self._text(400, "DEST_NOT_DIR")
            return
        if error == "EXISTS":
            self._text(409, "EXISTS")
            return
        src_url, dest, filename, final_path = prepared
        temp_path = os.path.join(dest, f".~copy_{secrets.token_hex(6)}.part")
        try:
            with open_lan_url(src_url, timeout=60) as response, open(temp_path, "wb") as out:
                while True:
                    chunk = response.read(512 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            os.replace(temp_path, final_path)
            self._text(200, "COPIED\t" + filename)
        except Exception as exc:
            logger.exception("Synchronous copy failed")
            self._text(500, f"COPY_ERROR: {exc}")
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

    def _handle_copy_start(self, params: dict):
        prepared, _, error = self._prepare_copy(params)
        if error == "BAD_URL":
            self._text(400, "BAD_URL")
            return
        if error == "DEST_NOT_DIR":
            self._text(400, "DEST_NOT_DIR")
            return
        if error == "EXISTS":
            self._text(409, "EXISTS")
            return
        src_url, dest, filename, final_path = prepared
        token = self.server.copy_manager.start(src_url, dest, filename, final_path)
        self._text(200, token)

    def do_POST(self):
        self._text(405, "METHOD_NOT_ALLOWED")

    def log_message(self, fmt, *args):
        logger.debug("%s - %s", self.client_address[0], fmt % args)


def create_server(port: int = RECEIVER_PORT, host: str = "0.0.0.0"):
    return ReceiverServer((host, port), ReceiverHandler)


def run_receiver(port: int = RECEIVER_PORT):
    logger.info(
        "Receiver starting on %s:%s (KMPlayer=%s, WMP=%s)",
        "0.0.0.0",
        port,
        find_kmplayer(),
        find_wmplayer(),
    )
    server = create_server(port)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        logger.info("Receiver stopped")
    return 0
