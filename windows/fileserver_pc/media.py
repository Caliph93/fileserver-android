import logging
import os
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .network import open_lan_url

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

if IS_WINDOWS:
    import winreg
    import win32api
    import win32con
    import win32gui
    import win32process
else:
    winreg = None
    win32api = win32con = win32gui = win32process = None

AUDIO_EXTS = {"mp3", "wav", "wma"}
SUB_EXTS = {"srt", "ass", "sub", "vtt"}
ALLOWED_CMDS = {"volup", "voldown", "seekf", "seekb", "fs", "exit"}

_STATE_LOCK = threading.Lock()
LAST_VIDEO_URL = None
LAST_VIDEO_SET_AT = 0.0


def get_file_ext_from_url(url: str) -> str:
    try:
        path = urlsplit(url).path or ""
        if "." in path:
            return path.lower().rsplit(".", 1)[-1]
    except Exception:
        pass
    return ""


def _program_dirs():
    if not IS_WINDOWS:
        return []
    dirs = []
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        value = os.environ.get(name)
        if value:
            dirs.append(value)
    return dirs


def _find_in_registry(exe_names):
    if not IS_WINDOWS:
        return None
    roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    for exe_name in exe_names:
        subkeys = [
            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
            rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
        ]
        for root in roots:
            for subkey in subkeys:
                try:
                    with winreg.OpenKey(root, subkey) as key:
                        value, _ = winreg.QueryValueEx(key, "")
                    if value and os.path.isfile(value):
                        return value
                except OSError:
                    continue
    return None


def find_kmplayer():
    registry_path = _find_in_registry(("KMPlayer64.exe", "KMPlayer.exe"))
    if registry_path:
        return registry_path
    candidates = [
        r"KMPlayer 64X\KMPlayer64.exe",
        r"KMPlayer\KMPlayer.exe",
    ]
    for base in _program_dirs():
        for candidate in candidates:
            path = os.path.join(base, candidate)
            if os.path.isfile(path):
                return path
    return None


def find_wmplayer():
    candidates = [
        r"Windows Media Player\wmplayer.exe",
    ]
    for base in _program_dirs():
        for candidate in candidates:
            path = os.path.join(base, candidate)
            if os.path.isfile(path):
                return path
    if IS_WINDOWS:
        system_root = os.environ.get("SystemRoot")
        if system_root:
            path = os.path.join(system_root, "System32", "wmplayer.exe")
            if os.path.isfile(path):
                return path
    return None


def find_media_window():
    if not IS_WINDOWS:
        return None
    targets = ("kmplayer", "wmplayer")
    found = []

    def enum_handler(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if not (win32gui.GetWindowText(hwnd) or "").strip():
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            handle = win32api.OpenProcess(
                win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ,
                False,
                pid,
            )
            try:
                exe = win32process.GetModuleFileNameEx(handle, 0)
            finally:
                win32api.CloseHandle(handle)
            base = os.path.basename(exe).lower()
            if any(target in base for target in targets):
                found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(enum_handler, None)
    except Exception:
        logger.exception("EnumWindows failed")
    return found[0] if found else None


def bring_to_front(hwnd):
    if not IS_WINDOWS or not hwnd:
        return
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        logger.debug("bring_to_front failed", exc_info=True)


def key_to_active(vk):
    win32api.keybd_event(vk, 0, 0, 0)
    win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)


def alt_f4():
    win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
    win32api.keybd_event(win32con.VK_F4, 0, 0, 0)
    win32api.keybd_event(win32con.VK_F4, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)


def send_cmd(cmd: str) -> bool:
    if not IS_WINDOWS:
        return False
    command = (cmd or "").lower().strip()
    if command not in ALLOWED_CMDS:
        return False
    hwnd = find_media_window()
    if not hwnd:
        return False
    bring_to_front(hwnd)
    time.sleep(0.05)
    key_map = {
        "volup": win32con.VK_UP,
        "voldown": win32con.VK_DOWN,
        "seekf": win32con.VK_RIGHT,
        "seekb": win32con.VK_LEFT,
        "fs": win32con.VK_RETURN,
    }
    if command == "exit":
        alt_f4()
    else:
        key_to_active(key_map[command])
    return True


def _focus_when_ready(timeout: float = 2.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd = find_media_window()
        if hwnd:
            bring_to_front(hwnd)
            return
        time.sleep(0.12)


def _launch(argv, focus: bool = True):
    process = subprocess.Popen(argv, close_fds=True)
    if focus:
        threading.Thread(target=_focus_when_ready, daemon=True).start()
    return process


def _remember_video(url: str):
    global LAST_VIDEO_URL, LAST_VIDEO_SET_AT
    with _STATE_LOCK:
        LAST_VIDEO_URL = url
        LAST_VIDEO_SET_AT = time.time()


def get_last_video_url():
    with _STATE_LOCK:
        return LAST_VIDEO_URL


def play_media(media_url: str):
    ext = get_file_ext_from_url(media_url)
    if ext in AUDIO_EXTS:
        wmp = find_wmplayer()
        if wmp:
            _launch([wmp, media_url], focus=False)
            return True, "LAUNCHED"
        km = find_kmplayer()
        if km:
            _launch([km, media_url], focus=True)
            return True, "LAUNCHED"
        return False, "Windows Media Player not found at expected paths"

    km = find_kmplayer()
    if km:
        _remember_video(media_url)
        _launch([km, media_url], focus=True)
        return True, "LAUNCHED"
    wmp = find_wmplayer()
    if wmp:
        _remember_video(media_url)
        _launch([wmp, media_url], focus=True)
        return True, "LAUNCHED"
    return False, "KMPlayer not found"


def kill_media_players():
    for image in ("KMPlayer.exe", "KMPlayer64.exe"):
        try:
            subprocess.run(
                ["taskkill", "/F", "/IM", image],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=10,
            )
        except Exception:
            pass
    time.sleep(0.25)


def _subtitle_dir() -> Path:
    base = Path(tempfile.gettempdir()) / "FileServerPC" / "subs"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _cleanup_old_subtitles(directory: Path, max_age: float = 86400.0):
    now = time.time()
    try:
        for path in directory.iterdir():
            try:
                if path.is_file() and now - path.stat().st_mtime > max_age:
                    path.unlink()
            except OSError:
                continue
    except OSError:
        pass


def download_subtitle_to_temp(sub_url: str) -> str:
    ext = get_file_ext_from_url(sub_url)
    if ext not in SUB_EXTS:
        raise ValueError("BAD_SUB_EXT")
    directory = _subtitle_dir()
    _cleanup_old_subtitles(directory)
    local_path = directory / f"sub_{int(time.time() * 1000)}_{secrets.token_hex(3)}.{ext}"
    temp_path = local_path.with_suffix(local_path.suffix + ".part")
    try:
        with open_lan_url(sub_url, timeout=30) as response, open(temp_path, "wb") as out:
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 64 * 1024 * 1024:
                    raise ValueError("SUB_TOO_LARGE")
                out.write(chunk)
        os.replace(temp_path, local_path)
        return str(local_path)
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass


def _subtitle_worker(sub_url: str, video_url: str, km_path: str):
    local_sub = None
    try:
        local_sub = download_subtitle_to_temp(sub_url)
        kill_media_players()
        argv = [km_path, video_url, "/sub", local_sub]
        try:
            process = subprocess.Popen(argv, close_fds=True)
        except Exception:
            process = subprocess.Popen([km_path, video_url, local_sub], close_fds=True)
        _ = process
        _focus_when_ready(2.5)
        logger.info("Subtitle loaded: %s", os.path.basename(local_sub))
    except Exception:
        logger.exception("Loading subtitle failed")


def start_subtitle_restart(sub_url: str, video_url: str, km_path: str):
    threading.Thread(
        target=_subtitle_worker,
        args=(sub_url, video_url, km_path),
        daemon=True,
        name="load-subtitle",
    ).start()
