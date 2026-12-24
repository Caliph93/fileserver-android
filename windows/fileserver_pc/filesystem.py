import os
import secrets
import string
import threading
import time
from pathlib import Path

from .network import open_lan_url

INVALID_FILENAME_CHARS = set('<>:"/\\|?*')
RESERVED_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def is_internal_temp_name(name: str) -> bool:
    return name.startswith(".~")


def sanitize_filename(raw_name: str) -> str:
    name = (raw_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(
        ch for ch in name
        if ch not in INVALID_FILENAME_CHARS and ord(ch) >= 32
    )
    name = name.strip().rstrip(". ")
    if not name or name in (".", ".."):
        return "file"
    stem = name.split(".", 1)[0].upper()
    if stem in RESERVED_DEVICE_NAMES:
        name = "_" + name
    if len(name) > 240:
        root, ext = os.path.splitext(name)
        ext = ext[:20]
        name = root[: 240 - len(ext)].rstrip(". ") + ext
    return name or "file"


def _registry_folder_value(winreg, label: str) -> str:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        ) as key:
            value, _ = winreg.QueryValueEx(key, label)
            return str(value)
    except Exception:
        return ""


def shell_quick_folders():
    folders = [
        ("Desktop", "Desktop"),
        ("Documents", "Personal"),
        ("Downloads", "{374DE290-123F-4565-8979-6140773D2590}"),
        ("Pictures", "My Pictures"),
    ]
    if os.name == "nt":
        import winreg
        out = []
        for name, value_name in folders:
            path = _registry_folder_value(winreg, value_name)
            if path and os.path.isdir(path):
                out.append({"label": name, "path": path})
        return out
    home = Path.home()
    out = []
    for name, folder_name in (
        ("Desktop", "Desktop"),
        ("Documents", "Documents"),
        ("Downloads", "Downloads"),
        ("Pictures", "Pictures"),
    ):
        path = home / folder_name
        if path.is_dir():
            out.append({"label": name, "path": str(path)})
    return out


def list_drives():
    if os.name != "nt":
        return [{"label": "/", "path": "/"}]
    out = []
    for letter in string.ascii_uppercase:
        drive = f"{letter}:\\"
        if os.path.exists(drive):
            out.append({"label": drive, "path": drive})
    return out


def list_dirs(path: str):
    out = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                if entry.is_dir() and not is_internal_temp_name(entry.name):
                    out.append({"label": entry.name, "path": os.path.join(path, entry.name)})
            except OSError:
                continue
    out.sort(key=lambda item: item["label"].casefold())
    return out


def parent_dir(path: str) -> str:
    parent = os.path.dirname(path)
    if parent and parent != path and os.path.isdir(parent):
        return parent
    return ""


class CopyCanceled(Exception):
    pass


class CopyManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}

    def _cleanup_stale_locked(self):
        now = time.time()
        stale = [
            token for token, job in self._jobs.items()
            if job.get("ended_at") and now - job["ended_at"] > 900
        ]
        for token in stale:
            self._jobs.pop(token, None)

    def start(self, src_url: str, dest: str, filename: str, final_path: str) -> str:
        with self._lock:
            self._cleanup_stale_locked()
            token = secrets.token_hex(6)
            while token in self._jobs:
                token = secrets.token_hex(6)
            job = {
                "status": "running",
                "name": filename,
                "path": final_path,
                "src": src_url,
                "done": 0,
                "total": -1,
                "error": "",
                "cancel": False,
                "started_at": time.time(),
                "ended_at": 0.0,
            }
            self._jobs[token] = job
        threading.Thread(
            target=self._worker,
            args=(token, job),
            daemon=True,
            name=f"copy-{token}",
        ).start()
        return token

    def state(self, token: str):
        with self._lock:
            job = self._jobs.get(token)
            if not job:
                return None
            return {
                "status": job["status"],
                "name": job["name"],
                "done": job["done"],
                "total": job["total"],
                "error": job["error"],
            }

    def cancel(self, token: str):
        with self._lock:
            job = self._jobs.get(token)
            if not job:
                return None
            if job["status"] == "running":
                job["cancel"] = True
                return "CANCELING"
            return "NOT_RUNNING"

    def _worker(self, token: str, job: dict):
        dest = os.path.dirname(job["path"])
        tmp_path = os.path.join(dest, f".~copy_{token}.part")
        try:
            with open_lan_url(job["src"], timeout=60) as response, open(tmp_path, "wb") as out:
                try:
                    length = int(response.headers.get("Content-Length") or -1)
                except (TypeError, ValueError):
                    length = -1
                with self._lock:
                    job["total"] = length if length >= 0 else -1
                while True:
                    with self._lock:
                        canceled = job["cancel"]
                    if canceled:
                        raise CopyCanceled()
                    chunk = response.read(512 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    with self._lock:
                        job["done"] += len(chunk)
            os.replace(tmp_path, job["path"])
            with self._lock:
                job["status"] = "done"
        except CopyCanceled:
            with self._lock:
                job["status"] = "canceled"
        except Exception as exc:
            with self._lock:
                job["status"] = "error"
                job["error"] = str(exc)
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            with self._lock:
                job["ended_at"] = time.time()
