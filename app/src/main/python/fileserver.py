#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# myfile.py — Full-featured File Server & Remote Controller
# Features:
# - Raw upload, multi-progress, cancel
# - Windows KMPlayer remote play & control
# - MP3 -> Windows Media Player
# - Subtitle (.srt/.ass) -> Windows KMPlayer (Restart & Load)
# - Auto private IP discovery (prefer 192.168.x.x)

import os, socket, threading, datetime, sys, mimetypes, json, time, html
from urllib.parse import quote, unquote, parse_qs, urlencode
from concurrent.futures import ThreadPoolExecutor, as_completed
import webbrowser, shutil as _shutil, subprocess

# only on non-Windows we may use ioctl to enumerate interfaces
if os.name != "nt":
    try:
        import fcntl, struct, array
    except Exception:
        fcntl = struct = array = None

HOST = "0.0.0.0"
PORT = 8000
ROOT = os.path.dirname(os.path.abspath(__file__)) if os.name == "nt" else "/storage/emulated/0"
CHUNK = 1024 * 1024  # 1 MiB

# --- File Type Definitions ---
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv"}
AUDIO_EXTS = {".mp3", ".wav", ".wma"}
SUB_EXTS = {".srt", ".ass", ".sub", ".vtt"}
IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".ico", ".tif", ".tiff"}
SHEET_EXTS = {".xls", ".xlsx", ".csv", ".ods"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"}
DOC_EXTS = {".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".log"}
CODE_EXTS = {".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css", ".json",
             ".xml", ".sh", ".c", ".cpp", ".h", ".java", ".go", ".rs", ".php",
             ".rb", ".sql", ".yml", ".yaml"}

# ---- Windows Receiver discovery/play ----
WIN_RECEIVER_PORT = 8765
_WIN_CACHE = {"ip": None, "ts": 0.0}
_WIN_CACHE_TTL = 60.0  # seconds
_WIN_SCAN_WORKERS = 80
_WIN_PROBE_TIMEOUT = 0.18

# ---------------- Helpers ----------------
def is_private_ip(ip):
    try:
        parts = ip.split(".")
        if len(parts) != 4: return False
        first = int(parts[0])
        second = int(parts[1])
        if first == 10: return True
        if first == 192 and second == 168: return True
        if first == 172 and 16 <= second <= 31: return True
        return False
    except Exception: return False

def _get_all_local_ips():
    """همه‌ی IPهای محلی (غیر loopback). برای اسکن چند ساب‌نت."""
    candidates = []

    # روش 1: ioctl (فقط روی لینوکس/اندروید)
    if os.name != "nt" and fcntl and struct and array:
        try:
            max_possible = 128
            bytes_num = max_possible * 32
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            names = array.array('B', b"\0" * bytes_num)
            outbytes = struct.unpack("iL", fcntl.ioctl(
                s.fileno(),
                0x8912,  # SIOCGIFCONF
                struct.pack("iL", bytes_num, names.buffer_info()[0])
            ))[0]
            namestr = names.tobytes()
            for i in range(0, outbytes, 40):
                ip_bytes = namestr[i+20:i+24]
                ip = socket.inet_ntoa(ip_bytes)
                if ip and not ip.startswith("127."):
                    candidates.append(ip)
        except Exception:
            pass

    # روش 2: UDP connect به 8.8.8.8
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            candidates.append(ip)
    except Exception:
        pass

    out = []
    for ip in candidates:
        if ip not in out:
            out.append(ip)
    return out

def get_local_ip():
    """Return best local IP (prefer private LAN - 192.168.x.x or 10.x.x.x)."""
    candidates = _get_all_local_ips()

    private_ips = [ip for ip in candidates if is_private_ip(ip)]
    if private_ips:
        # اولویت: 192.168.x.x > 10.x.x.x > 172.16-31.x.x
        private_ips.sort(key=lambda ip: (
            0 if ip.startswith("192.168.") else
            1 if ip.startswith("10.") else 2
        ))
        for ip in private_ips:
            if ip.startswith("192.168."):
                return ip
        return private_ips[0]

    # اگر هیچ private IP پیدا نشد، اولین غیر loopback
    non_loopback = [ip for ip in candidates if not ip.startswith("127.")]
    if non_loopback:
        return non_loopback[0]

    return "127.0.0.1"

_SERVER_URLS_CACHE = {"urls": None, "ts": 0.0}
_SERVER_URLS_TTL = 10.0

def get_server_urls():
    """آدرس‌های قابل‌دسترسی سرور (اول private LAN) برای نمایش بالای صفحه."""
    now = time.time()
    if _SERVER_URLS_CACHE["urls"] and (now - _SERVER_URLS_CACHE["ts"] < _SERVER_URLS_TTL):
        return _SERVER_URLS_CACHE["urls"]
    private = sorted(
        [ip for ip in _get_all_local_ips() if is_private_ip(ip)],
        key=lambda ip: (
            0 if ip.startswith("192.168.") else
            1 if ip.startswith("10.") else 2
        )
    )
    if not private:
        private = [get_local_ip()]
    urls = [f"http://{ip}:{PORT}/" for ip in private]
    _SERVER_URLS_CACHE["urls"] = urls
    _SERVER_URLS_CACHE["ts"] = now
    return urls

def http_date():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")

# ---------------- Pure-Python QR Code (byte mode, ECC-L, versions 1-6) ----------------
# (total data codewords, ec codewords per block, number of blocks, alignment centers)
_QR_SPEC = {
    1: (19,   7, 1, []),
    2: (34,  10, 1, [6, 18]),
    3: (55,  15, 1, [6, 22]),
    4: (80,  20, 1, [6, 26]),
    5: (108, 26, 1, [6, 30]),
    6: (136, 18, 2, [6, 34]),
}
_QR_GF_EXP = [0] * 512
_QR_GF_LOG = [0] * 256
def _qr_init_gf():
    x = 1
    for i in range(255):
        _QR_GF_EXP[i] = x
        _QR_GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _QR_GF_EXP[i] = _QR_GF_EXP[i - 255]
_qr_init_gf()

def _qr_gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _QR_GF_EXP[_QR_GF_LOG[a] + _QR_GF_LOG[b]]

def _qr_rs_gen(nsym):
    g = [1]
    for i in range(nsym):
        factor = _QR_GF_EXP[i]
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= _qr_gf_mul(c, factor)
            ng[j + 1] ^= c
        g = ng
    return g  # little-endian

def _qr_rs_encode(data, nsym):
    gen = _qr_rs_gen(nsym)[::-1]  # big-endian, gen[0] == 1
    msg = list(data) + [0] * nsym
    for i in range(len(data)):
        coef = msg[i]
        if coef:
            for j in range(1, len(gen)):
                msg[i + j] ^= _qr_gf_mul(gen[j], coef)
    return msg[len(data):]

def _qr_max_bytes(version):
    return (_QR_SPEC[version][0] * 8 - 12) // 8

def _qr_encode_codewords(data_bytes, version):
    data_cw_total, ec_per_block, num_blocks, _ = _QR_SPEC[version]
    bits = []
    def push(val, n):
        for b in range(n - 1, -1, -1):
            bits.append((val >> b) & 1)
    push(4, 4)  # byte mode
    push(len(data_bytes), 8)
    for b in data_bytes:
        push(b, 8)
    cap_bits = data_cw_total * 8
    for _ in range(min(4, cap_bits - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)
    cw = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        cw.append(v)
    pi = 0
    while len(cw) < data_cw_total:
        cw.append(0xEC if pi % 2 == 0 else 0x11)
        pi += 1
    data_per_block = data_cw_total // num_blocks
    blocks = [cw[i * data_per_block:(i + 1) * data_per_block] for i in range(num_blocks)]
    ec_blocks = [_qr_rs_encode(blk, ec_per_block) for blk in blocks]
    out = []
    for i in range(data_per_block):
        for b in blocks:
            out.append(b[i])
    for i in range(ec_per_block):
        for b in ec_blocks:
            out.append(b[i])
    return out

def _qr_bch_digit(data):
    d = 0
    while data:
        d += 1
        data >>= 1
    return d

def _qr_format_bits(ec_bits, mask):
    data = ((ec_bits & 3) << 3) | (mask & 7)
    d = data << 10
    while _qr_bch_digit(d) - _qr_bch_digit(0x537) >= 0:
        d ^= 0x537 << (_qr_bch_digit(d) - _qr_bch_digit(0x537))
    return ((data << 10) | d) ^ 0x5412

def _qr_build_matrix(version, codewords):
    _, _, _, centers = _QR_SPEC[version]
    size = 21 + 4 * (version - 1)
    m = [[None] * size for _ in range(size)]

    def finder(r0, c0):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    if 0 <= dr <= 6 and 0 <= dc <= 6:
                        dark = (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                        m[r][c] = 1 if dark else 0
                    else:
                        m[r][c] = 0
    finder(0, 0)
    finder(0, size - 7)
    finder(size - 7, 0)

    for i in range(8, size - 8):
        v = 1 if i % 2 == 0 else 0
        m[6][i] = v
        m[i][6] = v

    if centers:
        last = centers[-1]
        for cr in centers:
            for cc in centers:
                if (cr == 6 and cc == 6) or (cr == 6 and cc == last) or (cr == last and cc == 6):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        dark = (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0))
                        m[cr + dr][cc + dc] = 1 if dark else 0

    # reserve & set format info (ECC level L = 1, mask 0)
    fmt = _qr_format_bits(1, 0)
    for i in range(15):
        bit = (fmt >> i) & 1
        if i < 6:
            r = i
        elif i < 8:
            r = i + 1
        else:
            r = size - 15 + i
        m[r][8] = bit
    for i in range(15):
        bit = (fmt >> i) & 1
        if i < 8:
            c = size - i - 1
        elif i < 9:
            c = 7
        else:
            c = 15 - i - 1
        m[8][c] = bit
    m[size - 8][8] = 1  # dark module

    bitstream = []
    for cw in codewords:
        for b in range(7, -1, -1):
            bitstream.append((cw >> b) & 1)
    bi = 0
    inc = -1
    row = size - 1
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        while True:
            for c in (col, col - 1):
                if m[row][c] is None:
                    bit = bitstream[bi] if bi < len(bitstream) else 0
                    bi += 1
                    if (row + c) % 2 == 0:  # mask pattern 0
                        bit ^= 1
                    m[row][c] = bit
            row += inc
            if row < 0 or row >= size:
                row -= inc
                inc = -inc
                break
        col -= 2
    return m

def make_qr_svg(text, scale=6, border=4):
    raw = text.encode("utf-8")
    version = 6
    for v in range(1, 7):
        if len(raw) <= _qr_max_bytes(v):
            version = v
            break
    raw = raw[:_qr_max_bytes(version)]
    cw = _qr_encode_codewords(raw, version)
    m = _qr_build_matrix(version, cw)
    n = len(m)
    total = n + 2 * border
    parts = []
    for r in range(n):
        row = m[r]
        for c in range(n):
            if row[c]:
                parts.append(f"M{c + border} {r + border}h1v1h-1z")
    d = "".join(parts)
    px = total * scale
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}" '
        f'viewBox="0 0 {total} {total}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path d="{d}" fill="#000000"/></svg>'
    )

def sendall_safe(conn, data):
    try:
        conn.sendall(data)
        return True
    except Exception:
        return False

def sizeof_fmt(num, suffix="B"):
    for unit in ["","K","M","G","T"]:
        if abs(num) < 1024.0:
            return f"{num:.1f} {unit}{suffix}"
        num /= 1024.0
    return f"{num:.1f} P{suffix}"

def is_hidden_path(full_path, name):
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            GetFileAttributesW = ctypes.windll.kernel32.GetFileAttributesW
            GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
            GetFileAttributesW.restype = wintypes.DWORD
            attrs = GetFileAttributesW(full_path)
            if attrs == 0xFFFFFFFF: return False
            return bool(attrs & 0x2)
        else: return name.startswith(".")
    except Exception: return name.startswith(".")

def is_upload_temp_name(name):
    return ".~up_" in name and name.endswith(".part")

def get_ui_state_from_query(query_str):
    params = parse_qs(query_str or "", keep_blank_values=False)
    def norm_bool(v, default=False):
        if not v: return default
        v0 = str(v[0]).lower()
        return v0 in ("1","true","yes","on")
    def norm_choice(v, choices, default):
        if not v: return default
        v0 = str(v[0]).lower()
        return v0 if v0 in choices else default
    show_hidden = norm_bool(params.get("hidden"), default=False)
    sort_by = norm_choice(params.get("sort"), {"name","date","size","type"}, "date")
    order = norm_choice(params.get("order"), {"asc","desc"}, "desc")
    return {"show_hidden": show_hidden, "sort_by": sort_by, "order": order, "raw_params": params}

def build_query(params):
    flat = {}
    for k, v in params.items():
        if v: flat[k] = v[-1] if isinstance(v, list) else v
    return urlencode(flat)

_ICON_ORDER = ["folder", "video", "mp4", "audio", "image", "pdf", "doc", "sheet", "archive", "code", "default"]
_UI_ICON_ORDER = ["moon", "sun", "eye", "eyeoff", "upload", "gear", "arrowup", "arrowdown",
                  "gear_dark", "arrowup_dark", "arrowdown_dark"]
_SPRITE_ORDER = _ICON_ORDER + _UI_ICON_ORDER
_ICON_TILE = 18
_ICON_SPRITE_B64 = (
    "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"
)

def build_icon_css():
    rules = [".fi,.ic{background-image:url(data:image/png;base64," + _ICON_SPRITE_B64 + ");"
             "background-size:" + str(_ICON_TILE * len(_SPRITE_ORDER)) + "px " + str(_ICON_TILE) + "px;"
             "background-repeat:no-repeat}"]
    for i, k in enumerate(_SPRITE_ORDER):
        prefix = "fi-" if k in _ICON_ORDER else "ic-"
        rules.append(f".{prefix}{k}{{background-position:-{i * _ICON_TILE}px 0}}")
    return "\n".join(rules)

_ICON_CSS = build_icon_css()

def file_icon_svg(kind):
    if kind not in _ICON_ORDER:
        kind = "default"
    return f'<span class="fi fi-{kind}" aria-hidden="true"></span>'

def file_icon_kind(ext):
    if ext == ".mp4": return "mp4"
    if ext in VIDEO_EXTS: return "video"
    if ext in AUDIO_EXTS: return "audio"
    if ext in IMG_EXTS: return "image"
    if ext == ".pdf": return "pdf"
    if ext in SHEET_EXTS: return "sheet"
    if ext in ARCHIVE_EXTS: return "archive"
    if ext in CODE_EXTS: return "code"
    if ext in DOC_EXTS or ext in SUB_EXTS: return "doc"
    return "default"

def guess_type(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp4": return "video/mp4"
    if ext == ".mkv": return "video/x-matroska"
    if ext == ".mp3": return "audio/mpeg"
    if ext in SUB_EXTS: return "text/plain"
    return mimetypes.guess_type(path)[0] or "application/octet-stream"

# ---- Cookies-based UI state ----
def parse_cookies(cookie_header):
    out = {}
    if not cookie_header: return out
    for p in cookie_header.split(";"):
        if "=" in p:
            k, v = p.split("=", 1)
            out[k.strip()] = v.strip()
    return out

def get_ui_state_from_cookies(headers):
    c = parse_cookies(headers.get("Cookie", ""))
    show_hidden = c.get("fs_hidden", "0") == "1"
    sort_by = c.get("fs_sort", "date")
    if sort_by not in ("name","date","size","type"): sort_by = "date"
    order = c.get("fs_order", "desc")
    if order not in ("asc","desc"): order = "desc"
    return {"show_hidden": show_hidden, "sort_by": sort_by, "order": order, "raw_params": {}}

# ---- Windows receiver discovery ----
def _http_get_blocking(host, port, path, conn_timeout=1.5, max_total=1 << 20):
    """GET ساده؛ برای درخواست‌های طولانی (مثل کپی فایل) ادامه‌ی پاسخ را بدون تایم‌اوت می‌خواند."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(conn_timeout)
    try:
        s.connect((host, port))
    except Exception:
        try: s.close()
        except Exception: pass
        return None
    data = b""
    try:
        s.settimeout(None)
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n").encode("utf-8"))
        while True:
            part = s.recv(65536)
            if not part: break
            data += part
            if len(data) >= max_total: break
        return data
    except Exception:
        return data if data else None
    finally:
        try: s.close()
        except Exception: pass

def _http_get_simple(host, port, path, timeout=0.2, max_read=8192):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n").encode("utf-8")
        s.sendall(req)
        data = b""
        while len(data) < max_read:
            part = s.recv(4096)
            if not part: break
            data += part
        return data
    finally:
        try: s.close()
        except: pass

def _receiver_ping(ip):
    try:
        raw = _http_get_simple(ip, WIN_RECEIVER_PORT, "/ping", timeout=_WIN_PROBE_TIMEOUT)
        if b"200" in raw.split(b"\r\n", 1)[0]:
            return ip
    except Exception:
        pass
    return None

def receiver_scan_bases():
    """ساب‌نت‌های خصوصی همه‌ی اینترفیس‌های گوشی؛ اول 192.168، بعد 10، بعد 172.16-31"""
    bases = []
    seen = set()
    for ip in _get_all_local_ips():
        parts = ip.split(".")
        if len(parts) != 4: continue
        base = ".".join(parts[:3]) + "."
        if base in seen: continue
        first, second = int(parts[0]), int(parts[1])
        if first == 192 and second == 168: rank = 0
        elif first == 10: rank = 1
        elif first == 172 and 16 <= second <= 31: rank = 2
        else: rank = 3
        seen.add(base)
        bases.append((rank, base))
    bases.sort()
    return [b for _, b in bases][:4]

def scan_windows_receivers(collect_all=False, bases=None):
    """اسکن /pool پروب؛ اگر collect_all همه‌ی موارد را می‌سازد، وگرنه اولین را برمی‌گرداند"""
    if bases is None:
        bases = receiver_scan_bases() or []
    found = []
    with ThreadPoolExecutor(max_workers=_WIN_SCAN_WORKERS) as ex:
        futures = [ex.submit(_receiver_ping, base + str(i)) for base in bases for i in range(1, 255)]
        for f in as_completed(futures):
            ip = f.result()
            if ip:
                found.append(ip)
                if not collect_all:
                    for g in futures:
                        g.cancel()
                    break
    return found

def discover_windows_ip():
    now = time.time()
    if _WIN_CACHE["ip"] and (now - _WIN_CACHE["ts"] < _WIN_CACHE_TTL):
        return _WIN_CACHE["ip"]

    my_ip = get_local_ip()
    parts = my_ip.split(".")
    if len(parts) != 4: return None

    found = scan_windows_receivers(collect_all=False)
    if found:
        _WIN_CACHE["ip"] = found[0]
        _WIN_CACHE["ts"] = time.time()
        return found[0]
    return None

def send_play_to_windows(media_url):
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found"
    path = "/play?u=" + quote(media_url, safe="")
    try:
        raw = _http_get_simple(ip, WIN_RECEIVER_PORT, path, timeout=1.2, max_read=16384)
        ok = (b"200" in raw.split(b"\r\n", 1)[0])
        return ok, ("LAUNCHED" if ok else "Receiver error")
    except Exception as e: return False, f"Send failed: {e}"

def send_cmd_to_windows(cmd):
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found"
    path = "/cmd?c=" + quote(cmd, safe="")
    try:
        raw = _http_get_simple(ip, WIN_RECEIVER_PORT, path, timeout=1.0, max_read=4096)
        ok = (b"200" in raw.split(b"\r\n", 1)[0])
        return ok, ("OK" if ok else "Receiver error")
    except Exception as e: return False, f"Send failed: {e}"

def send_sub_to_windows(sub_url):
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found"
    path = "/loadsub?u=" + quote(sub_url, safe="")
    try:
        raw = _http_get_simple(ip, WIN_RECEIVER_PORT, path, timeout=1.2)
        ok = (b"200" in raw.split(b"\r\n", 1)[0])
        return ok, ("SUB LOADED" if ok else "Receiver error")
    except Exception as e: return False, str(e)

def _receiver_err(code, msg, what):
    """پیام خطای دقیق بر اساس کد وضعیت گیرنده ویندوز"""
    if code == b"404":
        return f"Receiver outdated: /{what} not found — update 'pc ba srt.py' on PC and run fileserver.bat"
    if code == b"403":
        return "Receiver refused (LAN/ACL) — client IP not allowed on PC"
    if code == b"400":
        return f"Bad request ({msg or what})"
    if code == b"500":
        return f"Receiver error: {msg}"
    if code:
        return f"Receiver code {code.decode()}: {msg or what}"
    return "Receiver error"

# ---- Copy to PC (phone -> Windows) ----
def fetch_windows_dir(d=""):
    """لیست پوشه‌های ویندوز. خروجی: (dict|None, msg)"""
    ip = discover_windows_ip()
    if not ip: return None, "Windows receiver not found on LAN (port %d)" % WIN_RECEIVER_PORT
    path = "/listdir?d=" + quote(d, safe="")
    raw = _http_get_blocking(ip, WIN_RECEIVER_PORT, path, conn_timeout=2.0)
    if raw is None: return None, "Receiver unreachable at %s:%d" % (ip, WIN_RECEIVER_PORT)
    parts = raw.split(b"\r\n\r\n", 1)
    body = parts[1] if len(parts) > 1 else b""
    code = status_code_of(raw)
    if code != b"200":
        return None, _receiver_err(code, msg_from_body(body), "listdir")
    try:
        return json.loads(body.decode("utf-8", errors="ignore")), ""
    except Exception:
        return None, "Bad response"

def status_code_of(raw):
    """['HTTP/1.1','409','Conflict'] → b'409'"""
    try:
        return raw.split(b"\r\n", 1)[0].split(b" ")[1]
    except Exception:
        return b""

def msg_from_body(raw, default=""):
    try:
        return raw.decode("utf-8", errors="ignore").strip() or default
    except Exception:
        return default

def send_copy_to_windows(href, dest, name, force=0):
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found on LAN (port %d)" % WIN_RECEIVER_PORT
    phone_ip = get_local_ip()
    media_url = f"http://{phone_ip}:{PORT}{href}"
    q = ("/copy?u=" + quote(media_url, safe="")
         + "&d=" + quote(dest, safe="")
         + "&name=" + quote(name, safe="")
         + ("&force=1" if force else ""))
    raw = _http_get_blocking(ip, WIN_RECEIVER_PORT, q, conn_timeout=2.0)
    if raw is None: return False, "Receiver unreachable at %s:%d" % (ip, WIN_RECEIVER_PORT)
    parts = raw.split(b"\r\n\r\n", 1)
    msg = msg_from_body(parts[1] if len(parts) > 1 else b"")
    code = status_code_of(raw)
    if code == b"409":
        return False, msg or "EXISTS"
    if code == b"200":
        return True, (msg or "COPIED")
    return False, _receiver_err(code, msg, "copy")

def start_copy_on_windows(href, dest, name, force=0):
    """شروع کپی پس‌زمینه‌ای روی ویندوز. خروجی: (ok, token|msg)"""
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found on LAN (port %d)" % WIN_RECEIVER_PORT
    phone_ip = get_local_ip()
    media_url = f"http://{phone_ip}:{PORT}{href}"
    q = ("/copystart?u=" + quote(media_url, safe="")
         + "&d=" + quote(dest, safe="")
         + "&name=" + quote(name, safe="")
         + ("&force=1" if force else ""))
    raw = _http_get_blocking(ip, WIN_RECEIVER_PORT, q, conn_timeout=2.0)
    if raw is None: return False, "Receiver unreachable at %s:%d" % (ip, WIN_RECEIVER_PORT)
    parts = raw.split(b"\r\n\r\n", 1)
    msg = msg_from_body(parts[1] if len(parts) > 1 else b"")
    code = status_code_of(raw)
    if code == b"409":
        return False, msg or "EXISTS"
    if code == b"200" and msg:
        return True, msg  # token
    return False, _receiver_err(code, msg, "copystart")

def get_copy_state_from_windows(token):
    """وضعیت کپی. خروجی: (dict|None, msg)"""
    ip = discover_windows_ip()
    if not ip: return None, "Windows receiver not found on LAN (port %d)" % WIN_RECEIVER_PORT
    raw = _http_get_blocking(ip, WIN_RECEIVER_PORT,
                             "/copystate?t=" + quote(token, safe=""), conn_timeout=2.0)
    if raw is None: return None, "Receiver unreachable at %s:%d" % (ip, WIN_RECEIVER_PORT)
    parts = raw.split(b"\r\n\r\n", 1)
    body = parts[1] if len(parts) > 1 else b""
    code = status_code_of(raw)
    if code != b"200":
        return None, _receiver_err(code, msg_from_body(body), "copystate")
    try:
        return json.loads(body.decode("utf-8", errors="ignore")), ""
    except Exception:
        return None, "Bad response"

def cancel_copy_on_windows(token):
    ip = discover_windows_ip()
    if not ip: return False, "Windows receiver not found on LAN (port %d)" % WIN_RECEIVER_PORT
    raw = _http_get_blocking(ip, WIN_RECEIVER_PORT,
                             "/copycancel?t=" + quote(token, safe=""), conn_timeout=2.0)
    if raw is None: return False, "Receiver unreachable"
    parts = raw.split(b"\r\n\r\n", 1)
    msg = msg_from_body(parts[1] if len(parts) > 1 else b"")
    code = status_code_of(raw)
    if code == b"200": return True, (msg or "CANCELING")
    return False, _receiver_err(code, msg, "copycancel")

# ---------------- Directory listing ----------------
def list_directory(path, rel_path="/", ui=None):
    if ui is None:
        ui = {"show_hidden": False, "sort_by": "date", "order": "desc", "raw_params": {}}
    show_hidden = ui.get("show_hidden", False)
    sort_by = ui.get("sort_by", "date")
    order = ui.get("order", "desc")

    entries = []
    try:
        for entry in os.scandir(path):
            try:
                st = entry.stat()
                mtime = st.st_mtime
                size = st.st_size if not entry.is_dir() else 0
            except Exception: mtime, size = 0, 0
            name = entry.name
            fullp = os.path.join(path, name)
            if is_upload_temp_name(name): continue
            if not show_hidden and is_hidden_path(fullp, name): continue
            entries.append((name, entry.is_dir(), mtime, size))
    except PermissionError:
        return "<h3>🚫 Permission Denied</h3>".encode("utf-8")

    def sort_key(item):
        name, is_dir, mtime, size = item
        if sort_by == "name": return name.lower()
        if sort_by == "size": return size
        if sort_by == "type":
            ext = os.path.splitext(name)[1].lower()
            kind = "folder" if is_dir else file_icon_kind(ext)
            rank = _ICON_ORDER.index(kind) if kind in _ICON_ORDER else len(_ICON_ORDER)
            return (rank, ext, name.lower())
        return mtime
    rev = (order == "desc")
    dirs = sorted([e for e in entries if e[1]], key=sort_key, reverse=rev)
    files = sorted([e for e in entries if not e[1]], key=sort_key, reverse=rev)

    state_params = {"hidden": ["1" if show_hidden else "0"], "sort": [sort_by], "order": [order]}
    state_qs = build_query(state_params)
    qs_suffix = ""  # clean URLs

    order_cls = "order-asc" if order == "asc" else ""
    eye_off_class = "" if show_hidden else "off"
    sort_name_active = "active" if sort_by == "name" else ""
    sort_date_active = "active" if sort_by == "date" else ""
    sort_size_active = "active" if sort_by == "size" else ""
    sort_type_active = "active" if sort_by == "type" else ""

    file_names = [name for (name, is_dir, _mt, _sz) in entries if not is_dir]
    filelist_json = json.dumps(file_names)

    server_urls = get_server_urls()
    serverinfo_html = " &nbsp;•&nbsp; ".join(
        f'<a href="{u}">{u}</a> '
        f'<button class="btn small qr-btn" type="button" data-url="{u}" '
        f'onclick="showQR(this)">QR</button>'
        for u in server_urls
    )
    base_url = server_urls[0] if server_urls else f"http://{get_local_ip()}:{PORT}/"

    head = """
<!doctype html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<style>
:root {
  --bg: #111; --text: #eee; --link: #6ea8fe; --muted: #9aa7b2;
  --border: rgba(255,255,255,0.12); --row: rgba(255,255,255,0.05);
  --btn-bg: rgba(255,255,255,0.03); --ctrl-bg: #000; --danger:#ff4d4d;
  --hover-row: rgba(255,255,255,0.06);
  --panel:#111; --panel-2:#111; --dialog-bg:#111; --toast-bg:#111;
  --backdrop:rgba(0,0,0,0.45); --scroll-thumb:rgba(255,255,255,0.18);
  --btn-hover:rgba(255,255,255,0.06);
  --active-bg:rgba(255,255,255,0.03); --active-border:var(--link); --active-text:var(--link);
  --seg-active-bg:rgba(255,255,255,0.03); --seg-active-text:var(--link);
}
:root[data-theme="light"] {
  color-scheme: light;
  --bg: #fff; --text: #111; --link: #0b61ff; --muted: #54616c;
  --border: rgba(0,0,0,0.18); --row: rgba(0,0,0,0.06);
  --btn-bg: rgba(0,0,0,0.03); --ctrl-bg: #fff; --danger:#e02d2d;
  --hover-row: rgba(0,0,0,0.05);
  --panel:#fff; --panel-2:#fafafa; --dialog-bg:#fff; --toast-bg:#fff;
  --backdrop:rgba(0,0,0,0.45); --scroll-thumb:rgba(0,0,0,0.22);
  --btn-hover:rgba(0,0,0,0.06);
  --active-bg:rgba(0,0,0,0.03); --active-border:var(--link); --active-text:var(--link);
  --seg-active-bg:rgba(0,0,0,0.03); --seg-active-text:var(--link);
}
:root[data-theme="dark"] { color-scheme: dark; }

html, body {background: var(--bg); color: var(--text)}
body{font-family:system-ui,Segoe UI,Roboto,Arial,monospace;margin:12px}
a, .name a {color: var(--text); text-decoration:none}
a:hover, .name a:hover {color: var(--link); text-decoration:underline}
.container{max-width:980px;margin:0 auto}
.header{margin:0 0 8px 0;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
#list-root .header h2{margin:6px 2px 2px;font-size:1.02rem;font-weight:600;letter-spacing:.01em;color:var(--text)}
.btn{padding:6px 10px;border-radius:6px;border:1px solid var(--border);background:var(--btn-bg);color:inherit;cursor:pointer;box-shadow:none;transition:background .12s ease,border-color .12s ease,color .12s ease}
.btn:hover{background:var(--btn-hover)}
.btn.active{background:var(--active-bg);border-color:var(--active-border);color:var(--active-text)}
.small{padding:6px 10px}
.seg{display:inline-flex;border:1px solid var(--border);border-radius:8px;overflow:hidden;height:30px;box-sizing:border-box;background:var(--btn-bg)}
.seg .seg-item{padding:0 11px;border:0;background:transparent;color:inherit;cursor:pointer;display:inline-flex;align-items:center;box-sizing:border-box}
.seg .seg-item + .seg-item{border-left:1px solid var(--border)}
.seg .seg-item:hover{background:var(--hover-row);color:var(--text)}
.seg .seg-item.active{background:var(--seg-active-bg);color:var(--seg-active-text)}
.ic{display:inline-block;width:18px;height:18px;flex:0 0 auto;vertical-align:middle}
.icon-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;height:30px;padding:0 9px;line-height:1;box-sizing:border-box}
.icon-btn .ic{display:block}
#themeBtn .ic-sun{display:none}
:root[data-theme="light"] #themeBtn .ic-moon{display:none}
:root[data-theme="light"] #themeBtn .ic-sun{display:block}
#hiddenBtn .ic-eyeoff{display:none}
#hiddenBtn.off .ic-eye{display:none}
#hiddenBtn.off .ic-eyeoff{display:block}
#orderBtn .ic-arrowup{display:none}
#orderBtn.order-asc .ic-arrowdown{display:none}
#orderBtn.order-asc .ic-arrowup{display:block}
:root[data-theme="light"] #settingsBtn .ic-gear{background-position:-342px 0}
:root[data-theme="light"] #orderBtn .ic-arrowup{background-position:-360px 0}
:root[data-theme="light"] #orderBtn .ic-arrowdown{background-position:-378px 0}
ul{list-style:none;padding:0;margin:0}
#list-root ul{background:var(--panel);border:1px solid var(--border);border-radius:10px;overflow:hidden}
li{padding:9px 13px;border-bottom:1px solid var(--row);display:flex;justify-content:space-between;align-items:center;gap:8px;transition:background-color .12s ease}
#list-root li:last-child{border-bottom:0}
li:hover{background:var(--hover-row)}
li:focus-within{background:var(--hover-row)}
.name{flex:1;min-width:0;display:flex;align-items:center;overflow:hidden}
.name a{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}
#list-root .name a.fs-back-btn{display:inline-flex;align-items:center;gap:8px;height:32px;padding:0 13px 0 10px;border:1px solid var(--border);border-radius:8px;background:var(--btn-bg);color:var(--text);font-weight:600;font-size:0.9em;line-height:1;text-decoration:none;overflow:visible;text-overflow:clip;transition:background .12s ease,border-color .12s ease,color .12s ease}
#list-root .name a.fs-back-btn:hover{background:var(--btn-hover);border-color:var(--link);color:var(--link);text-decoration:none}
#list-root .name a.fs-back-btn svg{width:18px;height:18px;color:var(--link);flex:0 0 auto;display:block}
.meta{color:var(--muted);font-size:0.78em;white-space:nowrap;flex:0 0 auto;min-width:0;text-align:center;padding:1px 7px;border:1px solid var(--border);border-radius:6px;background:var(--btn-bg)}
.meta:empty{display:none}
.actions{display:inline-flex;gap:6px;align-items:center;flex:0 0 auto}
.menu-btn{background:transparent;border-color:transparent;box-shadow:none;border-radius:6px;padding:4px 8px;color:var(--muted)}
.menu-btn:hover{background:var(--hover-row);color:var(--text);border-color:transparent}
li.file:hover{background:var(--hover-row)}
.icon{width:16px;height:16px;display:block}
.fi{display:block;width:18px;height:18px;flex:0 0 auto;margin-right:6px}
__ICONCSS__
.toast{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);background:var(--toast-bg);color:var(--text);padding:9px 14px;border-radius:8px;border:1px solid var(--border);display:none;z-index:100}
.serverinfo{margin:0 0 8px 0;padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--btn-bg);font-size:0.9em;color:var(--muted);word-break:break-all;line-height:1.6}
.serverinfo a{color:var(--link);text-decoration:none}
.serverinfo a:hover{text-decoration:underline}

/* upload UI */
.upload-box{margin:6px 0 12px 0;display:none;max-height:220px;overflow-y:auto;padding:2px}
.seq-toggle{display:inline-flex;align-items:center;gap:6px;font-size:0.82em;color:var(--muted);cursor:pointer;user-select:none;padding:4px 9px;border:1px solid var(--border);border-radius:8px;background:var(--btn-bg)}
.seq-toggle input{appearance:none;-webkit-appearance:none;box-sizing:border-box;width:30px;height:16px;margin:0;border-radius:999px;background:var(--row);border:1px solid var(--border);position:relative;cursor:pointer;transition:background .15s,border-color .15s}
.seq-toggle input::after{content:"";position:absolute;top:1px;left:1px;width:12px;height:12px;border-radius:50%;background:var(--muted);transition:transform .15s,background .15s}
.seq-toggle input:checked{background:var(--link);border-color:var(--link)}
.seq-toggle input:checked::after{transform:translateX(14px);background:#fff}
.settings-box{background:var(--bg);border:1px solid var(--border);border-radius:14px;padding:16px 18px 14px;max-width:340px;width:90%;box-sizing:border-box;box-shadow:0 10px 30px rgba(0,0,0,0.6);display:flex;flex-direction:column;gap:14px}
.settings-title{font-size:1.02em;font-weight:600}
.settings-box .seq-toggle{display:flex;width:100%;box-sizing:border-box;flex-direction:row-reverse;justify-content:space-between;font-size:0.9em;padding:9px 11px;border-radius:7px}
.settings-close{align-self:flex-end}
.confirm-box{background:var(--bg);border:1px solid var(--border);border-radius:14px;padding:16px 18px 14px;max-width:340px;width:90%;box-sizing:border-box;box-shadow:0 10px 30px rgba(0,0,0,0.6);display:flex;flex-direction:column;gap:10px}
.confirm-title{font-size:1.02em;font-weight:600}
.confirm-msg{color:var(--muted);font-size:0.9em;line-height:1.5;word-break:break-word}
.confirm-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:4px}
.confirm-danger{border-color:rgba(255,77,77,0.45);color:var(--danger)}
.upload-item{margin-bottom:8px;padding:9px 11px;border:1px solid var(--border);border-radius:10px;background:var(--panel-2);box-shadow:none}
.upload-row{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:7px;font-size:0.82em;color:var(--muted)}
.upload-label{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.upload-item .btn{border:0;background:transparent;color:var(--muted);padding:2px 6px;border-radius:6px;font-size:0.95em;line-height:1}
.upload-item .btn:hover{background:var(--row);color:var(--text)}
.upload-tag{font-size:0.78em;opacity:0.7;border:1px solid var(--border);border-radius:999px;padding:0 5px;margin-right:3px;letter-spacing:0.02em}
.upload-bar{height:6px;border-radius:999px;background:var(--row);overflow:hidden}
.upload-bar-inner{height:100%;width:0;border-radius:999px;background:var(--link);transition:width .18s ease}
/* conflict dialog */
.conflict-backdrop{position:fixed;inset:0;background:rgba(0,0,0,0.45);display:none;align-items:center;justify-content:center;z-index:50}
.conflict-box{background:var(--bg);border-radius:12px;padding:18px 20px 12px;border:1px solid var(--border);max-width:320px;width:90%;box-shadow:0 10px 30px rgba(0,0,0,0.6)}
.conflict-title{font-size:1.05em;margin-bottom:4px}
.conflict-name{color:var(--muted);margin-bottom:12px;font-size:0.9em;word-break:break-all}
.conflict-actions{display:flex;flex-direction:column;gap:6px}
.conflict-btn{border:0;background:transparent;color:var(--link);padding:6px 10px;border-radius:8px;cursor:pointer;text-align:center}
.conflict-btn:hover{background:var(--row)}
/* full-name reveal */
.namereveal{position:fixed;inset:0;background:rgba(0,0,0,0.45);display:none;align-items:center;justify-content:center;z-index:80}
.namereveal-box{background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:16px 18px;max-width:90%;max-height:70vh;overflow:auto;box-shadow:0 10px 30px rgba(0,0,0,0.6);display:flex;flex-direction:column;gap:12px}
.namereveal-text{word-break:break-all;font-size:1rem;line-height:1.5;user-select:text;-webkit-user-select:text}
.namereveal-box .btn{align-self:flex-end}
/* QR dialog */
.qrdialog-box{background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:16px 18px;width:min(72vw,300px);max-width:92%;box-sizing:border-box;flex:0 0 auto;box-shadow:0 10px 30px rgba(0,0,0,0.6);display:flex;flex-direction:column;gap:12px;align-items:center}
.qrdialog-url{color:var(--muted);font-size:0.9em;width:100%;direction:ltr;unicode-bidi:plaintext;text-align:center;word-break:break-all;overflow-wrap:anywhere;white-space:normal}
.qrdialog-box img{display:block;width:100%;height:auto;border-radius:8px}
.serverinfo .qr-btn{padding:3px 8px;font-size:0.85em}
/* per-file actions menu */
.filemenu{position:fixed;display:none;flex-direction:column;min-width:180px;background:var(--bg);border:1px solid var(--border);border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,0.5);z-index:90;overflow:hidden;padding:4px 0}
.filemenu.open{display:flex}
.filemenu button{display:block;width:100%;text-align:left;padding:10px 15px;border:0;background:transparent;color:inherit;cursor:pointer;font-size:0.92em;white-space:nowrap}
.filemenu button:hover{background:var(--hover-row)}
/* copy-to-PC dialog */
.copydlg-backdrop{position:fixed;inset:0;background:rgba(0,0,0,0.45);display:none;align-items:center;justify-content:center;z-index:70}
.copydlg-box{background:var(--bg);border:1px solid var(--border);border-radius:12px;padding:14px 16px 12px;max-width:420px;width:92%;max-height:80vh;display:flex;flex-direction:column;box-shadow:0 10px 30px rgba(0,0,0,0.6)}
.copydlg-title{font-size:1.05em;margin-bottom:2px}
.copydlg-name{color:var(--muted);font-size:0.85em;word-break:break-all;margin-bottom:2px}
.copydlg-path{color:var(--muted);font-size:0.8em;margin:4px 0 8px;word-break:break-all}
.copydlg-list{flex:1;overflow:auto;border:1px solid var(--border);border-radius:8px;min-height:180px;margin-bottom:10px}
.copydlg-list button{display:block;width:100%;text-align:left;padding:7px 10px;border:0;background:transparent;color:inherit;cursor:pointer;border-bottom:1px solid var(--row)}
.copydlg-list button:hover{background:var(--hover-row)}
.copydlg-foot{display:flex;gap:8px;justify-content:flex-end}
.settings-box,.confirm-box,.conflict-box,.namereveal-box,.qrdialog-box,.copydlg-box,.filemenu{background:var(--dialog-bg);border:1px solid var(--border);border-radius:10px;box-shadow:none}
.namereveal,.conflict-backdrop,.copydlg-backdrop{background:var(--backdrop)}
::-webkit-scrollbar{width:8px;height:8px}
::-webkit-scrollbar-thumb{background:var(--scroll-thumb);border-radius:4px}
::-webkit-scrollbar-track{background:transparent}
@media (max-width:600px){ body{font-size:14px} .meta{font-size:0.85em} }


/* === dark theme v3 — neutral charcoal palette (revert = delete this block) === */
:root[data-theme="dark"] {
  --bg: #0c0c0d;
  --text: #ededef;
  --link: #6ea8fe;
  --muted: #97979f;
  --border: rgba(255,255,255,0.11);
  --row: rgba(255,255,255,0.07);
  --btn-bg: rgba(255,255,255,0.05);
  --ctrl-bg: #0c0c0d;
  --danger: #ff5a5a;
  --hover-row: rgba(255,255,255,0.05);
  --panel: #141415;
  --panel-2: #171718;
  --dialog-bg: #18181a;
  --toast-bg: #1c1c1e;
  --backdrop: rgba(0,0,0,0.62);
  --scroll-thumb: rgba(255,255,255,0.18);
  --btn-hover: rgba(255,255,255,0.09);
  --active-bg: rgba(110,168,254,0.14);
  --active-border: rgba(110,168,254,0.35);
  --active-text: #d6e8ff;
  --seg-active-bg: rgba(110,168,254,0.18);
  --seg-active-text: #dcecff;
  color-scheme: dark;
}
:root[data-theme="dark"] .name a:hover { color: #a9d0ff; text-decoration: none; }
:root[data-theme="dark"] #list-root .header h2 { color: #d6d6db; }
/* === end dark theme v3 === */
</style>
<script>
(function initTheme(){
  try{
    const saved = localStorage.getItem('theme') || 'dark';
    document.documentElement.setAttribute('data-theme', saved);
  }catch(e){}
})();

function setTheme(next){
  document.documentElement.setAttribute('data-theme', next);
  try{ localStorage.setItem('theme', next); }catch(e){}
}

function toggleTheme(){
  const cur = document.documentElement.getAttribute('data-theme') || 'dark';
  const nxt = (cur==='dark'?'light':'dark');
  setTheme(nxt);
}

function setCookie(k,v,days){
  let exp=""; if(days){const d=new Date(); d.setTime(d.getTime()+days*24*60*60*1000); exp="; expires="+d.toUTCString();}
  document.cookie = k+"="+v+exp+"; path=/";
}
function getCookie(k){
  const found = document.cookie.split(";").map(s=>s.trim()).find(s=>s.startsWith(k+"="));
  return found ? found.split("=")[1] : "";
}

function applyUI(){
  const hidden=getCookie("fs_hidden")||"0";
  const sort=getCookie("fs_sort")||"date";
  const order=getCookie("fs_order")||"desc";
  const eye=document.getElementById("hiddenBtn");
  if(eye) eye.classList.toggle("off", hidden!=="1");
  ["name","date","size","type"].forEach(function(k){
    const el=document.querySelector('.seg-item[data-k="'+k+'"]');
    if(el) el.classList.toggle("active", sort===k);
  });
  const ob=document.getElementById("orderBtn");
  if(ob) ob.classList.toggle("order-asc", order==="asc");
}

function toggleHidden(){
  const cur=getCookie("fs_hidden")||"0";
  setCookie("fs_hidden", (cur==="1"?"0":"1"), 365);
  applyUI();
  refreshCurrentList();
}
function openSettings(){ const d=document.getElementById("settingsDlg"); if(d) d.style.display="flex"; }
function closeSettings(){ const d=document.getElementById("settingsDlg"); if(d) d.style.display="none"; }
function skipCancelConfirm(){
  const c=document.getElementById("skipCancelChk");
  if(c) return c.checked;
  try{ return localStorage.getItem("fs_skip_cancel")==="1"; }catch(e){ return false; }
}
function saveSkipCancelMode(){
  try{
    const c=document.getElementById("skipCancelChk");
    localStorage.setItem("fs_skip_cancel", (c && c.checked) ? "1" : "0");
  }catch(e){}
}
let _confirmResolve=null;
function resolveConfirm(ok){
  const d=document.getElementById("confirmDlg");
  if(d) d.style.display="none";
  const r=_confirmResolve; _confirmResolve=null;
  if(r) r(!!ok);
}
function askConfirm(msg, title){
  return new Promise(function(resolve){
    const d=document.getElementById("confirmDlg");
    if(!d){ resolve(false); return; }
    if(_confirmResolve){ resolve(false); return; }
    const t=document.getElementById("confirmTitle");
    const m=document.getElementById("confirmMsg");
    if(t) t.textContent=title || "Are you sure?";
    if(m) m.textContent=msg || "";
    _confirmResolve=resolve;
    d.style.display="flex";
  });
}
async function confirmCancel(msg){
  if(skipCancelConfirm()) return true;
  return await askConfirm(msg || "Cancel this process?", "Cancel process?");
}
function setSort(k){
  setCookie("fs_sort", k, 365);
  applyUI();
  refreshCurrentList();
}
function toggleOrder(){
  const cur = getCookie("fs_order") || "desc";
  const nxt = (cur === "asc" ? "desc" : "asc");
  setCookie("fs_order", nxt, 365);
  applyUI();
  refreshCurrentList();
}

async function copyLink(aHref) {
  try {
    const u = new URL(aHref, window.location.origin);
    u.search = "";
    const text = u.toString();
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text; ta.style.position="fixed"; ta.style.opacity="0";
      document.body.appendChild(ta); ta.focus(); ta.select();
      document.execCommand("copy"); document.body.removeChild(ta);
    }
    showToast("Copied ✔");
  } catch (e) {
    showToast("Copy failed ✖");
  }
}

// KMPlayer (Video)
async function openKM(aHref) {
  try {
    const u = new URL(aHref, window.location.origin);
    u.search = "";
    showToast("Sending to Windows…");
    showKmCtrl();
    const resp = await fetch("/__kmremote__?href=" + encodeURIComponent(u.pathname), { method: "GET" });
    const text = await resp.text();
    if (resp.ok) showToast("Playing on Windows ✔");
    else showToast(text || "Failed");
  } catch (e) { showToast("Failed"); }
}

// WMP (Audio)
async function openWMP(aHref) {
  try {
    const u = new URL(aHref, window.location.origin);
    u.search = "";
    showToast("Sending to Windows…");
    const resp = await fetch("/__kmremote__?href=" + encodeURIComponent(u.pathname), { method: "GET" });
    const text = await resp.text();
    if (resp.ok) showToast("Playing on Windows Media Player ✔");
    else showToast(text || "Failed");
  } catch (e) { showToast("Failed"); }
}

// Subtitle Load
async function loadSub(aHref) {
  try {
    const u = new URL(aHref, window.location.origin);
    u.search = "";
    showToast("Loading subtitle on Windows…");
    const resp = await fetch("/__kmsub__?href=" + encodeURIComponent(u.pathname), { method: "GET" });
    const text = await resp.text();
    if (resp.ok) showToast("Subtitle Loaded ✔ (Restarted)");
    else showToast(text || "Failed");
  } catch (e) { showToast("Failed"); }
}

// Copy to Windows PC
let copyState = null;
function showCopyDlg(){ const el=document.getElementById("copyDialog"); if(el) el.style.display="flex"; }
function hideCopyDlg(){ const el=document.getElementById("copyDialog"); if(el) el.style.display="none"; copyState=null; }

function showNameReveal(text){
  const el=document.getElementById("nameReveal");
  const tx=document.getElementById("nameRevealText");
  if(!el||!tx) return;
  tx.textContent = text || "";
  el.style.display = "flex";
}
function hideNameReveal(){
  const el=document.getElementById("nameReveal");
  if(el) el.style.display = "none";
}

function closeFileMenu(){
  const m=document.getElementById("fileMenu");
  if(m) m.classList.remove("open");
}

function showQRForUrl(url){
  const dlg = document.getElementById("qrDialog");
  const urlEl = document.getElementById("qrUrl");
  const box = document.getElementById("qrBox");
  if(!dlg || !box) return;
  if(urlEl) urlEl.textContent = url;
  box.innerHTML = '<img alt="QR code" src="/__qr__?u=' + encodeURIComponent(url) + '">';
  dlg.style.display = "flex";
}
function showQR(btn){
  showQRForUrl(btn.getAttribute("data-url") || "");
}
function hideQR(){
  const d = document.getElementById("qrDialog");
  if(d) d.style.display = "none";
}
function fileAbsUrl(href){
  const root = document.getElementById("list-root");
  let base = (root && root.getAttribute("data-base")) || (location.origin + "/");
  base = base.replace(/\\/+$/, "");
  return base + (href.charAt(0) === "/" ? href : "/" + href);
}
function openFileMenu(ev, btn){
  ev.preventDefault(); ev.stopPropagation();
  const m=document.getElementById("fileMenu");
  if(!m) return;
  if(m.classList.contains("open") && m._anchor === btn){ closeFileMenu(); return; }
  m._anchor = btn;
  const href = btn.getAttribute("data-href") || "";
  const kind = btn.getAttribute("data-kind") || "other";
  const items = [];
  items.push(["🔗 Copy link", function(){ copyLink(href); }]);
  items.push(["📱 QR code", function(){ showQRForUrl(fileAbsUrl(href)); }]);
  if(kind === "video") items.push(["▶️ Play on KMPlayer", function(){ openKM(href); }]);
  else if(kind === "audio") items.push(["🎵 Play on WMP", function(){ openWMP(href); }]);
  else if(kind === "sub") items.push(["💬 Load subtitle", function(){ loadSub(href); }]);
  items.push(["💻 Copy to Windows PC", function(){ openCopyDlg(href); }]);
  m.innerHTML = "";
  items.forEach(function(it){
    const b=document.createElement("button");
    b.type="button"; b.textContent=it[0];
    b.onclick=function(e){ e.stopPropagation(); closeFileMenu(); it[1](); };
    m.appendChild(b);
  });
  m.classList.add("open");
  m.style.visibility="hidden"; m.style.left="0px"; m.style.top="0px";
  const r=btn.getBoundingClientRect();
  const mw=m.offsetWidth, mh=m.offsetHeight;
  let left=r.right-mw; if(left<8) left=8;
  let top=r.bottom+6;
  if(top+mh>window.innerHeight-8) top=r.top-mh-6;
  if(top<8) top=8;
  m.style.left=left+"px"; m.style.top=top+"px"; m.style.visibility="visible";
}
document.addEventListener("click", function(e){
  const m=document.getElementById("fileMenu");
  if(m && m.classList.contains("open") && !m.contains(e.target)
     && !(e.target.closest && e.target.closest(".menu-btn"))) closeFileMenu();
});
window.addEventListener("scroll", closeFileMenu, true);
window.addEventListener("resize", closeFileMenu);

async function fetchPcDir(d){
  const resp = await fetch("/__listdir_pc__?d=" + encodeURIComponent(d || ""));
  const text = await resp.text();
  if (!resp.ok) throw new Error(text || "PC list failed");
  return JSON.parse(text);
}

async function openCopyDlg(aHref) {
  let name = "";
  try{
    const p = new URL(aHref, window.location.origin).pathname;
    name = decodeURIComponent(p.split("/").pop() || "");
  }catch(e){}
  if (!name) return;
  copyState = { href: aHref, name: name, dest: "", parent: "" };
  showCopyDlg();
  const pathEl = document.getElementById("copyPath");
  const nameEl = document.getElementById("copyFileName");
  const listEl = document.getElementById("copyList");
  if (nameEl) nameEl.textContent = name;
  if (pathEl) pathEl.textContent = "Connecting…";
  if (listEl) listEl.innerHTML = "";
  showToast("Connecting to Windows…");
  let start = "";
  try{ start = localStorage.getItem("pc_copy_dest") || ""; }catch(e){}
  try{
    const j = await fetchPcDir(start);
    renderCopyDlg(j);
  }catch(e){
    hideCopyDlg();
    showToast(e.message || "Windows receiver not found ✖");
  }
}

function renderCopyDlg(j) {
  copyState.dest = j.path || "";
  copyState.parent = j.parent || "";
  const pathEl = document.getElementById("copyPath");
  const listEl = document.getElementById("copyList");
  if (pathEl) pathEl.textContent = j.path ? j.path : "🗂 My PC (drives)";
  if (j.error) showToast(j.error);
  if (!listEl) return;
  listEl.innerHTML = "";
  const srt = j.shortcuts || [];
  if (srt.length){
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;padding:6px 8px;border-bottom:1px solid var(--row)";
    srt.forEach(function(sc){
      const b = document.createElement("button");
      b.type = "button";
      b.style.cssText = "border:1px solid var(--border);border-radius:6px;background:transparent;color:var(--link);padding:3px 8px;cursor:pointer;font-size:0.85em";
      b.textContent = "📍 " + sc.label;
      b.onclick = function(){ copyOpenDir(sc.path); };
      row.appendChild(b);
    });
    listEl.appendChild(row);
  }
  if (copyState.parent){
    const up = document.createElement("button");
    up.type = "button";
    up.textContent = "⬆️ .. (parent)";
    up.onclick = function(){ copyOpenDir(copyState.parent); };
    listEl.appendChild(up);
  }
  (j.dirs || []).forEach(function(d){
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = "📁 " + d.label;
    b.onclick = function(){ copyOpenDir(d.path); };
    listEl.appendChild(b);
  });
  const ok = document.createElement("div");
  ok.style.cssText = "padding:8px 10px;color:var(--muted);font-size:0.85em";
  ok.textContent = "Destination folder selected: " + (j.path ? j.path : "(drives root)");
  listEl.appendChild(ok);
}

async function copyOpenDir(d) {
  try{
    const j = await fetchPcDir(d);
    renderCopyDlg(j);
  }catch(e){
    showToast("Can't open folder");
    try{ renderCopyDlg(await fetchPcDir(copyState.dest)); }catch(e2){ hideCopyDlg(); }
  }
}

async function copyRequest(href, dest, name, force) {
  const resp = await fetch("/__copystart__?href=" + encodeURIComponent(href)
    + "&dest=" + encodeURIComponent(dest)
    + "&name=" + encodeURIComponent(name)
    + (force ? "&force=1" : ""));
  const text = (await resp.text()).trim();
  if (resp.ok){
    let token = text;
    try{
      const j = JSON.parse(text);
      if (j && j.ok && j.token) token = j.token;
    }catch(e){}
    return { status: resp.status, token: token, text: text };
  }
  return { status: resp.status, token: "", text: text };
}

// ---- Global operation queue (sequential by default) ----
const FS_QUEUE = [];
let FS_ACTIVE = 0;
function fsSeqEnabled(){
  const c = document.getElementById("seqChk");
  return c ? c.checked : true;
}
function saveSeqMode(){
  try{
    const c = document.getElementById("seqChk");
    localStorage.setItem("fs_seq", (c && c.checked) ? "1" : "0");
  }catch(e){}
  fsPump();
}
function fsEnqueue(taskFn){
  return new Promise(function(resolve){
    FS_QUEUE.push({ fn: taskFn, resolve: resolve });
    fsPump();
  });
}
function fsPump(){
  const seq = fsSeqEnabled();
  while (FS_QUEUE.length && (!seq || FS_ACTIVE === 0)){
    const job = FS_QUEUE.shift();
    FS_ACTIVE++;
    Promise.resolve().then(job.fn).then(
      function(v){ job.resolve(v); },
      function(){ job.resolve(undefined); }
    ).then(function(){
      FS_ACTIVE--;
      fsPump();
    });
    if (seq) break;
  }
}

function setQueuedLabel(label, name){
  if (!label) return;
  label.textContent = "";
  const tag = document.createElement("span");
  tag.className = "upload-tag";
  tag.textContent = "Queued";
  label.appendChild(tag);
  label.appendChild(document.createTextNode(" " + name));
}

function createCopyItem(name) {
  const box = document.getElementById("uploadBox");
  const list = document.getElementById("uploadList");
  if (!box || !list) return null;
  box.style.display = "block";
  const item = document.createElement("div");
  item.className = "upload-item";
  item.innerHTML = '<div class="upload-row"><span class="upload-label"></span><button class="btn small" type="button" title="Cancel">✖</button></div><div class="upload-bar"><div class="upload-bar-inner"></div></div>';
  const lbl = item.querySelector(".upload-label");
  setQueuedLabel(lbl, name);
  list.appendChild(item);
  return item;
}

function removeCopyItemLater(item, delayMs) {
  const box = document.getElementById("uploadBox");
  const list = document.getElementById("uploadList");
  setTimeout(function(){
    if (item && item.parentNode) item.parentNode.removeChild(item);
    if (list && box && !list.children.length) box.style.display = "none";
  }, delayMs);
}

function startCopyPoll(token, nm, item) {
  return new Promise(function(resolve){
  const label = item.querySelector(".upload-label");
  const bar = item.querySelector(".upload-bar-inner");
  let lastBytes = 0, lastT = Date.now(), fails = 0, done = false, iv = null;
  const finalize = function(msg, delay, success){
    if (done) return;
    done = true;
    if (iv) clearInterval(iv);
    if (success) {
      if (label) label.textContent = "Copied to PC ✔ " + nm;
      if (bar) bar.style.width = "100%";
      showToast(msg);
      navigateInternal(location.pathname + location.search);
      removeCopyItemLater(item, delay);
    } else {
      showToast(msg);
      removeCopyItemLater(item, delay);
    }
    resolve(success);
  };
  iv = setInterval(async function(){
    let st = null;
    try{
      const r = await fetch("/__copystate__?t=" + encodeURIComponent(token));
      if (!r.ok) throw new Error(await r.text());
      st = await r.json();
      fails = 0;
    }catch(e){
      const m = e.message || "";
      if (m.indexOf("UNKNOWN_JOB") !== -1){ finalize("Copy job expired ✖", 500, false); return; }
      fails += 1;
      if (fails > 40) finalize("Copy connection lost ✖", 500, false);
      return;
    }
    if (st.status === "done"){ finalize("Copied to PC ✔", 2000, true); return; }
    if (st.status === "canceled"){ finalize("Copy canceled", 1000, false); return; }
    if (st.status === "error"){ finalize("Copy failed: " + (st.error || "error"), 3000, false); return; }
    if (st.status === "running"){
      const b = st.done || 0, tot = st.total || -1;
      const now = Date.now();
      const dt = now - lastT || 1;
      const speed = Math.max(0, (b - lastBytes) * 1000 / dt);
      lastT = now; lastBytes = b;
      const pct = tot > 0 ? Math.round((b / tot) * 100) : null;
      if (bar) bar.style.width = (pct === null ? 50 : pct) + "%";
      if (label) label.textContent = "Copying " + nm
        + (pct === null ? "" : " — " + pct + "%")
        + " — " + fmtSpeed(speed)
        + " — " + fmtBytes(b) + (tot > 0 ? " / " + fmtBytes(tot) : "");
    }
  }, 500);
  const cancelBtn = item.querySelector("button");
  if (cancelBtn) cancelBtn.addEventListener("click", async function(){
    if (done) return;
    const ok = await confirmCancel("Cancel copying " + nm + "?");
    if (!ok || done) return;
    finalize("Copy canceling…", 250, false);
    try{ await fetch("/__copycancel__?t=" + encodeURIComponent(token)); }catch(e){}
  });
  });
}

async function runCopyJob(st, item) {
  const label = item.querySelector(".upload-label");
  try{
    if (label) label.textContent = "Copying " + st.name + "…";
    let r = await copyRequest(st.href, st.dest, st.name, false);
    if (r.status === 409){
      const choice = await askConflict(st.name);
      if (choice === "skip"){ showToast("Copy skipped"); removeCopyItemLater(item, 800); return; }
      let nm = st.name;
      let f = false;
      if (choice === "overwrite") f = true;
      else if (choice === "rename") nm = autoRename(nm);
      if (label) label.textContent = "Copying " + nm + "…";
      r = await copyRequest(st.href, st.dest, nm, f);
      if (r.status === 409){ showToast("Name already exists ✖"); removeCopyItemLater(item, 1200); return; }
      st.name = nm;
    }
    if (r.status !== 200){ showToast(r.text || "Copy failed ✖"); removeCopyItemLater(item, 1500); return; }
    const token = r.token;
    if (!token){ showToast("Copy failed ✖"); removeCopyItemLater(item, 1500); return; }
    const nm = st.name;
    try{ localStorage.setItem("pc_copy_dest", st.dest); }catch(e){}
    if (label) label.textContent = "Copying " + nm + "…";
    await startCopyPoll(token, nm, item);
  }catch(e){
    showToast("Copy failed ✖");
    removeCopyItemLater(item, 1500);
  }
}

async function copyConfirm() {
  if (!copyState) return;
  const st = { href: copyState.href, name: copyState.name, dest: copyState.dest };
  hideCopyDlg();
  const item = createCopyItem(st.name);
  if (!item){ showToast("Copy failed ✖"); return; }
  const state = { aborted: false };
  const btn = item.querySelector("button");
  const preCancel = async function(){
    if (state.aborted) return;
    const ok = await confirmCancel("Cancel copy of " + st.name + "?");
    if (!ok || state.aborted) return;
    state.aborted = true;
    showToast("Copy canceled");
    removeCopyItemLater(item, 300);
  };
  if (btn) btn.addEventListener("click", preCancel);
  fsEnqueue(function(){
    if (state.aborted) return Promise.resolve();
    if (btn) btn.removeEventListener("click", preCancel);
    return runCopyJob(st, item);
  });
}

// KMPlayer Control
function showKmCtrl(){
  const el = document.getElementById("kmctrl");
  if (el) el.style.display = "flex";
}
function hideKmCtrl(){
  const el = document.getElementById("kmctrl");
  if (el) el.style.display = "none";
}
async function kmCmd(c){
  try{
    const r = await fetch("/__kmremote_cmd__?c=" + encodeURIComponent(c));
    if(!r.ok) showToast("Cmd failed");
    if (c === "exit") hideKmCtrl();
  }catch(e){ showToast("Cmd failed"); }
}

let toastTimer=null;
function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display="block";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function(){ el.style.display="none"; }, 1800);
}

window.currentFiles = [];
function refreshCurrentFiles(){
  const root = document.getElementById("list-root");
  if (!root) { window.currentFiles = []; return; }
  try{
    const raw = root.getAttribute("data-files") || "[]";
    window.currentFiles = JSON.parse(raw);
  }catch(e){ window.currentFiles = []; }
}

window.uploadingNames = new Set();
function getCurrentRelPath(){
  let p = window.location.pathname || "/";
  if (!p.endsWith("/")) p += "/";
  return p;
}
function fmtBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B","KB","MB","GB","TB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) { val /= 1024; i++; }
  return val.toFixed(1) + " " + units[i];
}
function fmtSpeed(bps) { return fmtBytes(bps) + "/s"; }

function openUploadPicker() {
  const inp = document.getElementById("uploadInput");
  if (inp) inp.click();
}
function createUploadItem(files) {
  const box = document.getElementById("uploadBox");
  const list = document.getElementById("uploadList");
  if (!box || !list) return null;
  box.style.display = "block";
  const item = document.createElement("div");
  item.className = "upload-item";
  item.innerHTML = '<div class="upload-row"><span class="upload-label">Preparing upload…</span><button class="btn small" type="button" title="Cancel">✖</button></div><div class="upload-bar"><div class="upload-bar-inner"></div></div>';
  list.appendChild(item);
  return item;
}
function removeUploadItemLater(item, delayMs) {
  const box = document.getElementById("uploadBox");
  const list = document.getElementById("uploadList");
  setTimeout(function(){
    if (item && item.parentNode) item.parentNode.removeChild(item);
    if (list && box && !list.children.length) box.style.display = "none";
  }, delayMs);
}

function enqueueUploadFile(obj, rel){
  const item = createUploadItem();
  if (!item) return;
  const label = item.querySelector(".upload-label");
  const bar = item.querySelector(".upload-bar-inner");
  const cancelBtn = item.querySelector("button");
  setQueuedLabel(label, obj.remoteName);
  const state = { aborted: false, xhr: null };
  window.uploadingNames.add(obj.remoteName);
  cancelBtn.addEventListener("click", async function(){
    if (state.aborted) return;
    const ok = await confirmCancel("Cancel upload of " + obj.remoteName + "?");
    if (!ok || state.aborted) return;
    state.aborted = true;
    if (state.xhr && state.xhr.readyState !== 4){ try{ state.xhr.abort(); }catch(e){} }
    window.uploadingNames.delete(obj.remoteName);
    showToast("Upload canceled");
    removeUploadItemLater(item, 500);
  });
  fsEnqueue(function(){
    return new Promise(function(resolve){
      if (state.aborted){ resolve(); return; }
      if (label) label.textContent = "Uploading " + obj.remoteName + "…";
      const xhr = new XMLHttpRequest();
      state.xhr = xhr;
      const url = "/__upload__?p=" + encodeURIComponent(rel) + "&name=" + encodeURIComponent(obj.remoteName);
      xhr.open("POST", url, true);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      let lastT = Date.now(), lastLoaded = 0, finished = false;
      xhr.upload.onprogress = function(e){
        if (!e.lengthComputable || !bar || !label) return;
        const now = Date.now();
        const dt = now - lastT || 1;
        const speed = ((e.loaded - lastLoaded) * 1000) / dt;
        lastT = now; lastLoaded = e.loaded;
        const pct = Math.round((e.loaded / (obj.file.size || 1)) * 100);
        bar.style.width = pct + "%";
        label.textContent = "Uploading " + obj.remoteName
          + " — " + pct + "% — " + fmtSpeed(speed)
          + " — " + fmtBytes(e.loaded) + " / " + fmtBytes(obj.file.size);
      };
      function finish(ok){
        if (finished) return;
        finished = true;
        window.uploadingNames.delete(obj.remoteName);
        if (state.aborted){ resolve(); return; }
        if (ok){
          if (bar) bar.style.width = "100%";
          if (label) label.textContent = "Uploaded ✔ " + obj.remoteName;
          showToast("Uploaded: " + obj.remoteName);
          removeUploadItemLater(item, 1500);
          navigateInternal(location.pathname + location.search);
        } else {
          showToast("Upload error: " + obj.remoteName);
          removeUploadItemLater(item, 2500);
        }
        resolve();
      }
      xhr.onreadystatechange = function(){
        if (xhr.readyState === 4) finish(xhr.status === 200);
      };
      xhr.onerror = function(){ finish(false); };
      xhr.send(obj.file);
    });
  });
}

function autoRename(name) {
  const dot = name.lastIndexOf(".");
  const base = dot >= 0 ? name.slice(0, dot) : name;
  const ext  = dot >= 0 ? name.slice(dot) : "";
  const d = new Date();
  function pad(n){ return n<10 ? "0"+n : ""+n; }
  const ts = d.getFullYear().toString() + pad(d.getMonth()+1) + pad(d.getDate()) + "_" + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds());
  return base + "_" + ts + ext;
}

function askConflict(filename) {
  return new Promise(function(resolve){
    const dlg = document.getElementById("conflictDialog");
    const nameEl = document.getElementById("conflictName");
    if (!dlg || !nameEl) { resolve("overwrite"); return; }
    nameEl.textContent = filename;
    dlg.style.display = "flex";
    function done(choice){
      dlg.style.display = "none";
      ["overwrite","skip","rename"].forEach(function(act){
        const btn = document.querySelector('#conflictDialog button[data-act="'+act+'"]');
        if (btn) btn.onclick = null;
      });
      resolve(choice);
    }
    ["overwrite","skip","rename"].forEach(function(act){
      const btn = document.querySelector('#conflictDialog button[data-act="'+act+'"]');
      if (btn) btn.onclick = function(){ done(act); };
    });
  });
}

function isInternalLink(a) {
  const href = a.getAttribute("href");
  if (!href) return false;
  if (href.startsWith("http") || href.startsWith("mailto:") || href.startsWith("javascript:")) return false;
  return true;
}

let _navSeq = 0;
function refreshCurrentList(){
  return navigateInternal(location.pathname + location.search, { push: false });
}
async function navigateInternal(url, opts) {
  opts = opts || {};
  const seq = ++_navSeq;
  try {
    const resp = await fetch(url, { method: "GET", cache: "no-store", credentials: "same-origin" });
    if (seq !== _navSeq) return false;
    if (!resp.ok) { showToast("Load failed"); return false; }
    const html = await resp.text();
    if (seq !== _navSeq) return false;
    const tmp = document.createElement("div");
    tmp.innerHTML = html;
    const newRoot = tmp.querySelector("#list-root");
    const curRoot = document.getElementById("list-root");
    if (!newRoot || !curRoot) { showToast("Load failed"); return false; }
    curRoot.outerHTML = newRoot.outerHTML;
    refreshCurrentFiles();
    if (opts.push !== false) {
      const next = new URL(url, window.location.href);
      const target = next.pathname + next.search;
      if (target !== location.pathname + location.search) {
        history.pushState(null, "", target);
      }
    }
    applyUI();
    return true;
  } catch (e) {
    if (seq === _navSeq) showToast("Load error");
    return false;
  }
}

document.addEventListener("click", function(e){
  const a = e.target.closest("a");
  if (!a) return;
  if (!a.closest("li.dir")) return;   // فقط لینک‌های پوشه با SPA ناوبری شوند
  if (!isInternalLink(a)) return;
  const href = a.getAttribute("href");
  if (!href) return;
  e.preventDefault();
  navigateInternal(href);
});
window.addEventListener("popstate", function(e){ refreshCurrentList(); });

// Reveal full file name: hover title (desktop) + long-press (touch) + right-click
(function(){
  let lpTimer=null, sx=0, sy=0, lpFired=false;
  function lpClear(){ if(lpTimer){ clearTimeout(lpTimer); lpTimer=null; } }
  function fileAnchor(t){ return (t && t.closest) ? t.closest("a[download]") : null; }
  document.addEventListener("touchstart", function(e){
    const a=fileAnchor(e.target); if(!a) return;
    const t=e.touches[0]; if(!t) return;
    sx=t.clientX; sy=t.clientY; lpFired=false; lpClear();
    lpTimer=setTimeout(function(){ lpFired=true; showNameReveal(a.textContent||""); }, 500);
  }, {passive:true});
  document.addEventListener("touchmove", function(e){
    const t=e.touches[0]; if(!t) return;
    if(Math.abs(t.clientX-sx)>10 || Math.abs(t.clientY-sy)>10) lpClear();
  }, {passive:true});
  document.addEventListener("touchend", function(e){
    lpClear();
    if(lpFired){ lpFired=false; if(e.cancelable) e.preventDefault(); }
  }, {passive:false});
  document.addEventListener("click", function(e){
    if(lpFired){
      const a=fileAnchor(e.target);
      if(a){ e.preventDefault(); e.stopPropagation(); }
      lpFired=false;
    }
  }, true);
  document.addEventListener("contextmenu", function(e){
    const a=fileAnchor(e.target);
    if(a){ e.preventDefault(); showNameReveal(a.textContent||""); }
  });
})();
document.addEventListener("DOMContentLoaded", function(){
  applyUI(); refreshCurrentFiles();
  try{
    const c = document.getElementById("seqChk");
    const sv = localStorage.getItem("fs_seq");
    if (c && sv === "0") c.checked = false;
    const sc = document.getElementById("skipCancelChk");
    if (sc && localStorage.getItem("fs_skip_cancel") === "1") sc.checked = true;
  }catch(e){}
  const uploadInput = document.getElementById("uploadInput");
  if (!uploadInput) return;
  uploadInput.addEventListener("change", async function(ev){
    const picked = Array.from(ev.target.files || []);
    if (!picked.length) return;
    const rel = getCurrentRelPath();
    const existing = Array.isArray(window.currentFiles) ? window.currentFiles : [];
    const uploading = window.uploadingNames || new Set();
    const finalItems = [];
    for (let i = 0; i < picked.length; i++){
      const f = picked[i];
      let name = f.name;
      if (uploading.has(name)) { showToast("This file is already uploading"); continue; }
      if (existing.indexOf(name) !== -1){
        const choice = await askConflict(name);
        if (choice === "skip") continue;
        else if (choice === "rename") name = autoRename(name);
      }
      finalItems.push({ file: f, remoteName: name });
    }
    if (!finalItems.length) return;
    uploadInput.value = "";
    finalItems.forEach(function(obj){ enqueueUploadFile(obj, rel); });
  });
});
</script>
</head>
<body data-rel="__REL__">
<div class="container">
<div id="toast" class="toast"></div>

<div id="kmctrl" style="position:fixed;left:12px;right:12px;bottom:58px;display:none;gap:8px;flex-wrap:wrap;
  padding:10px;border:1px solid var(--border);border-radius:12px;background:var(--bg);z-index:60">
  <button class="btn small" onclick="kmCmd('seekb')">⏪</button>
  <button class="btn small" onclick="kmCmd('seekf')">⏩</button>
  <button class="btn small" onclick="kmCmd('voldown')">Vol-</button>
  <button class="btn small" onclick="kmCmd('volup')">Vol+</button>
  <button class="btn small" onclick="kmCmd('fs')">Full</button>
  <button class="btn small" onclick="kmCmd('exit')">Close</button>
</div>

<div id="conflictDialog" class="conflict-backdrop">
  <div class="conflict-box">
    <div class="conflict-title">File already exists!</div>
    <div class="conflict-name" id="conflictName"></div>
    <div class="conflict-actions">
      <button class="conflict-btn" data-act="overwrite">OVERWRITE</button>
      <button class="conflict-btn" data-act="skip">SKIP</button>
      <button class="conflict-btn" data-act="rename">RENAME</button>
    </div>
  </div>
</div>

<div id="copyDialog" class="copydlg-backdrop">
  <div class="copydlg-box">
    <div class="copydlg-title">💻 Copy to Windows PC</div>
    <div class="copydlg-name" id="copyFileName"></div>
    <div class="copydlg-path" id="copyPath"></div>
    <div class="copydlg-list" id="copyList"></div>
    <div class="copydlg-foot">
      <button class="btn small" type="button" onclick="copyOpenDir('')">🗂 Drives</button>
      <button class="btn small" type="button" onclick="hideCopyDlg()">Cancel</button>
      <button class="btn small" type="button" onclick="copyConfirm()" style="border-color:var(--link);color:var(--link)">📋 Copy here</button>
    </div>
  </div>
</div>

<div id="nameReveal" class="namereveal" onclick="if(event.target===this)hideNameReveal()">
  <div class="namereveal-box">
    <div class="namereveal-text" id="nameRevealText"></div>
    <button class="btn small" type="button" onclick="hideNameReveal()">Close</button>
  </div>
</div>

<div id="settingsDlg" class="namereveal" onclick="if(event.target===this)closeSettings()">
  <div class="settings-box">
    <div class="settings-title">Settings</div>
    <label class="seq-toggle" title="Do one file at a time"><input type="checkbox" id="seqChk" checked onchange="saveSeqMode()"> <span>1-by-1 (one file at a time)</span></label>
    <label class="seq-toggle" title="Don't ask before canceling uploads or copies"><input type="checkbox" id="skipCancelChk" onchange="saveSkipCancelMode()"> <span>Don't ask before canceling</span></label>
    <button class="btn small settings-close" type="button" onclick="closeSettings()">Close</button>
  </div>
</div>

<div id="confirmDlg" class="namereveal" onclick="if(event.target===this)resolveConfirm(false)">
  <div class="confirm-box">
    <div class="confirm-title" id="confirmTitle">Cancel process?</div>
    <div class="confirm-msg" id="confirmMsg"></div>
    <div class="confirm-actions">
      <button class="btn small" type="button" onclick="resolveConfirm(false)">No</button>
      <button class="btn small confirm-danger" type="button" onclick="resolveConfirm(true)">Yes, cancel</button>
    </div>
  </div>
</div>

<div id="fileMenu" class="filemenu"></div>

<div id="qrDialog" class="namereveal" onclick="if(event.target===this)hideQR()">
  <div class="qrdialog-box">
    <div class="qrdialog-url" id="qrUrl"></div>
    <div id="qrBox"></div>
    <button class="btn small" type="button" onclick="hideQR()">Close</button>
  </div>
</div>

<div class="serverinfo">🌐 Server: __SERVERINFO__</div>

<div class="header">
  <button id="themeBtn" class="btn small icon-btn" onclick="toggleTheme()" title="Theme"><span class="ic ic-moon"></span><span class="ic ic-sun"></span></button>
  <button id="hiddenBtn" class="btn small icon-btn __EYE__" onclick="toggleHidden()" title="Hidden"><span class="ic ic-eye"></span><span class="ic ic-eyeoff"></span></button>

  <div class="seg">
    <button class="seg-item __SNAME__" data-k="name" onclick="setSort('name')">Name</button>
    <button class="seg-item __SDATE__" data-k="date" onclick="setSort('date')">Date</button>
    <button class="seg-item __SSIZE__" data-k="size" onclick="setSort('size')">Size</button>
    <button class="seg-item __STYPE__" data-k="type" onclick="setSort('type')">Type</button>
  </div>

  <button id="orderBtn" class="btn small icon-btn __ORDERCLS__" onclick="toggleOrder()" title="Order"><span class="ic ic-arrowup"></span><span class="ic ic-arrowdown"></span></button>
  <button id="settingsBtn" class="btn small icon-btn" onclick="openSettings()" title="Settings"><span class="ic ic-gear"></span></button>
  <button id="uploadBtn" class="btn small icon-btn" style="margin-left:auto" onclick="openUploadPicker()" title="Upload"><span class="ic ic-upload"></span>Upload</button>
</div>

<div class="upload-box" id="uploadBox">
  <input id="uploadInput" type="file" multiple style="display:none">
  <div id="uploadList"></div>
</div>

<div id="list-root" data-files='__FILELIST__' data-base="__BASEURL__">
  <div class="header"><h2>📂 __DISPLAY_REL__</h2></div>
  <ul>
"""

    display_rel = rel_path.lstrip("/") or "/"
    head = (head
            .replace("__EYE__", eye_off_class)
            .replace("__SNAME__", sort_name_active)
            .replace("__SDATE__", sort_date_active)
            .replace("__SSIZE__", sort_size_active)
            .replace("__STYPE__", sort_type_active)
            .replace("__ORDERCLS__", order_cls)
            .replace("__REL__", rel_path)
            .replace("__DISPLAY_REL__", html.escape(display_rel))
            .replace("__SERVERINFO__", serverinfo_html)
            .replace("__BASEURL__", base_url)
            .replace("__ICONCSS__", _ICON_CSS)
            .replace("__FILELIST__", filelist_json.replace("'", "&#39;")))

    items = [head]

    try:
        if os.path.abspath(path) != os.path.abspath(ROOT):
            parent = os.path.dirname(rel_path.rstrip("/"))
            if not parent:
                parent = "/"
            if not parent.endswith("/"):
                parent += "/"
            items.append(
                '<li class="dir"><div class="name">'
                f'<a class="fs-back-btn" href="{quote(parent)}{qs_suffix}" title="Back to parent folder" aria-label="Back to parent folder">'
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5"/><path d="M11 18l-6-6 6-6"/></svg>'
                '<span>Back</span></a>'
                '</div><div class="meta"></div></li>'
            )
    except Exception:
        pass

    for name, is_dir, mtime, _ in dirs:
        href = quote(rel_path + name) + "/"
        items.append(
            '<li class="dir"><div class="name">'
            + file_icon_svg("folder")
            + f' <a href="{href}{qs_suffix}">{name}</a></div>'
            '<div class="meta"></div></li>'
        )

    for name, _, mtime, size in files:
        href = quote(rel_path + name)
        ext = os.path.splitext(name)[1].lower()
        if ext in VIDEO_EXTS:
            kind = "video"
        elif ext in AUDIO_EXTS:
            kind = "audio"
        elif ext in SUB_EXTS:
            kind = "sub"
        else:
            kind = "other"

        name_html = html.escape(name)
        items.append(
            '<li class="file"><div class="name">'
            + file_icon_svg(file_icon_kind(ext))
            + f' <a href="{href}{qs_suffix}" download title="{name_html}">{name_html}</a></div>'
            f'<div class="meta">{sizeof_fmt(size)}</div>'
            '<div class="actions">'
            f'<button class="btn small menu-btn" title="Actions" '
            f'data-href="{href}" data-kind="{kind}" onclick="openFileMenu(event,this)">⋮</button>'
            '</div></li>'
        )

    items.append("</ul></div></div></body></html>")
    return ("\n".join(items)).encode("utf-8")

# ---------------- Range parsing ----------------
def parse_range_header(range_header, file_size):
    if not range_header:
        return None
    try:
        unit, rng = range_header.split("=", 1)
        if unit.strip() != "bytes":
            return None
        first = rng.split(",", 1)[0].strip()
        if "-" not in first:
            return None
        start_s, end_s = first.split("-", 1)
        if start_s == "":
            n = int(end_s)
            if n <= 0: return None
            if n > file_size: return (0, file_size - 1)
            return (file_size - n, file_size - 1)
        else:
            start = int(start_s)
            end = int(end_s) if end_s != "" else file_size - 1
            if start < 0: start = 0
            if end >= file_size: end = file_size - 1
            if start > end: return None
            return (start, end)
    except Exception:
        return None

# ---------------- File serving ----------------
def serve_file(conn, file_path, method, headers):
    try:
        file_size = os.path.getsize(file_path)
    except Exception:
        return

    filename = os.path.basename(file_path)
    disp = "attachment; filename*=UTF-8''" + quote(filename)

    rng = parse_range_header(headers.get("Range"), file_size)
    if rng is None:
        start, end = 0, file_size - 1
        status = 200
    else:
        start, end = rng
        status = 206

    content_length = end - start + 1
    ctype = guess_type(file_path)
    is_media = ctype.startswith("video/") or ctype.startswith("audio/")

    hdr_lines = []
    hdr_lines.append("HTTP/1.1 200 OK" if status == 200 else "HTTP/1.1 206 Partial Content")
    hdr_lines.append(f"Date: {http_date()}")
    hdr_lines.append("Server: simple-py-socket/1.0")
    hdr_lines.append(f"Content-Type: {ctype}")
    if not is_media:
        hdr_lines.append(f"Content-Disposition: {disp}")
    if status == 206:
        hdr_lines.append(f"Content-Range: bytes {start}-{end}/{file_size}")
    hdr_lines.append(f"Content-Length: {content_length}")
    hdr_lines.append("Accept-Ranges: bytes")
    hdr_lines.append("Connection: close")
    hdr_lines.append("")
    hdr_lines.append("")

    if not sendall_safe(conn, ("\r\n".join(hdr_lines)).encode("utf-8")):
        return
    if method == "HEAD":
        return

    try:
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = content_length
            while remaining > 0:
                to_read = min(CHUNK, remaining)
                chunk = f.read(to_read)
                if not chunk: break
                if not sendall_safe(conn, chunk): break
                remaining -= len(chunk)
    except Exception:
        pass

# ---------------- Raw upload handling ----------------
def handle_upload(conn, query_str, headers, first_body_chunk):
    params = parse_qs(query_str or "", keep_blank_values=False)
    rel = params.get("p", ["/"])[0]
    name = params.get("name", [""])[0]
    if not rel: rel = "/"
    if not rel.startswith("/"): rel = "/" + rel
    filename = os.path.basename(name)
    if not filename:
        sendall_safe(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
        return

    dest_dir = os.path.normpath(os.path.join(ROOT, rel.lstrip("/")))
    try:
        if os.path.commonpath([os.path.abspath(dest_dir), os.path.abspath(ROOT)]) != os.path.abspath(ROOT):
            sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            return
    except Exception:
        sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
        return

    if not os.path.isdir(dest_dir):
        sendall_safe(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
        return

    dest_path = os.path.normpath(os.path.join(dest_dir, filename))
    try:
        if os.path.commonpath([os.path.abspath(dest_path), os.path.abspath(ROOT)]) != os.path.abspath(ROOT):
            sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            return
    except Exception:
        sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
        return

    try:
        content_length = int(headers.get("Content-Length", "0") or "0")
    except Exception: content_length = 0
    if content_length < 0:
        sendall_safe(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
        return

    remaining = content_length
    work_path = dest_path + f".~up_{int(time.time() * 1000)}.part"
    recv_ok = False
    try:
        with open(work_path, "wb") as f:
            body = first_body_chunk or b""
            if body:
                to_write = body[:remaining]
                f.write(to_write)
                remaining -= len(to_write)
            while remaining > 0:
                chunk = conn.recv(min(CHUNK, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
            if remaining > 0:
                raise RuntimeError("INCOMPLETE_UPLOAD")
        os.replace(work_path, dest_path)
        recv_ok = True
    except Exception:
        pass
    finally:
        if not recv_ok:
            try: os.remove(work_path)
            except Exception: pass

    msg = b"OK" if recv_ok else b"INCOMPLETE_UPLOAD"
    hdrs = [
        b"HTTP/1.1 200 OK" if recv_ok else b"HTTP/1.1 500 Internal Server Error",
        f"Date: {http_date()}".encode("utf-8"),
        b"Content-Type: text/plain; charset=utf-8",
        f"Content-Length: {len(msg)}".encode("utf-8"),
        b"Connection: close",
        b"",
        b""
    ]
    sendall_safe(conn, b"\r\n".join(hdrs))
    sendall_safe(conn, msg)

# ---------------- Request parsing ----------------
def parse_request(conn):
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 64 * 1024:
        part = conn.recv(4096)
        if not part: break
        data += part
    if not data: return None, None, None, None, None

    idx = data.find(b"\r\n\r\n")
    if idx == -1:
        header_bytes = data
        body = b""
    else:
        header_bytes = data[:idx+4]
        body = data[idx+4:]

    try: text = header_bytes.decode("iso-8859-1")
    except Exception: text = header_bytes.decode(errors="ignore")
    lines = text.split("\r\n")
    if not lines: return None, None, None, None, None
    request_line = lines[0].split()
    method = request_line[0].upper() if len(request_line) >= 1 else "GET"
    target = request_line[1] if len(request_line) >= 2 else "/"
    headers = {}
    for line in lines[1:]:
        if not line: continue
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    try:
        parts = target.split("?", 1)
        path_only = parts[0] if parts and parts[0] else "/"
        query_str = parts[1] if len(parts) > 1 else ""
    except Exception: path_only, query_str = "/", ""
    return method, path_only, query_str, headers, body

# ---------------- Client handler ----------------
def handle_client(conn, addr):
    try:
        parsed = parse_request(conn)
        if not parsed or parsed[0] is None: conn.close(); return
        method, target_path, query_str, headers, body_first = parsed
        if not target_path: target_path = "/"

        # --- Upload endpoint ---
        if target_path.startswith("/__upload__") and method == "POST":
            handle_upload(conn, query_str, headers, body_first)
            conn.close()
            return

        # --- Cheap health check (برای send2phone از سمت PC) ---
        if target_path.startswith("/__hi__") and method == "GET":
            body = b"OK"
            hdrs = ["HTTP/1.1 200 OK", f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- QR code (SVG) for server URL ---
        if target_path.startswith("/__qr__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=True)
            u = (params.get("u", [""])[0] or "").strip()
            if not u:
                urls = get_server_urls()
                u = urls[0] if urls else f"http://{get_local_ip()}:{PORT}/"
            u = u[:256]
            try:
                svg = make_qr_svg(u)
                body = svg.encode("utf-8")
                ctype = "image/svg+xml; charset=utf-8"
                code = "HTTP/1.1 200 OK"
            except Exception as e:
                body = ("QR error: %s" % e).encode("utf-8", errors="ignore")
                ctype = "text/plain; charset=utf-8"
                code = "HTTP/1.1 500 Internal Server Error"
            hdrs = [code, f"Date: {http_date()}", f"Content-Type: {ctype}",
                    f"Content-Length: {len(body)}", "Cache-Control: no-cache",
                    "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Windows receiver diag (برای عیب‌یابی «not found») ---
        if target_path.startswith("/__pingwin__") and method == "GET":
            bases = receiver_scan_bases()
            found = scan_windows_receivers(collect_all=True, bases=bases)
            state = {
                "local_ips": _get_all_local_ips(),
                "scan_bases": bases,
                "receiver_port": WIN_RECEIVER_PORT,
                "found_with_ping": sorted(found),
                "chosen": found[0] if found else None,
                "cached": _WIN_CACHE["ip"],
            }
            body = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
            hdrs = ["HTTP/1.1 200 OK",
                    f"Date: {http_date()}", "Content-Type: application/json; charset=utf-8",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- KMPlayer play endpoint ---
        if target_path.startswith("/__kmremote__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            href = params.get("href", [""])[0] or ""
            if not href.startswith("/"): href = "/" + href
            phone_ip = get_local_ip()
            media_url = f"http://{phone_ip}:{PORT}{href}"
            ok, msg = send_play_to_windows(media_url)
            body = (msg if ok else ("ERR: " + msg)).encode("utf-8", errors="ignore")
            hdrs = ["HTTP/1.1 200 OK" if ok else "HTTP/1.1 502 Bad Gateway",
                    f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8", f"Content-Length: {len(body)}",
                    "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Subtitle load endpoint ---
        if target_path.startswith("/__kmsub__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            href = params.get("href", [""])[0] or ""
            if not href.startswith("/"): href = "/" + href
            phone_ip = get_local_ip()
            sub_url = f"http://{phone_ip}:{PORT}{href}"
            ok, msg = send_sub_to_windows(sub_url)
            body = (msg if ok else ("ERR: " + msg)).encode("utf-8", errors="ignore")
            hdrs = ["HTTP/1.1 200 OK" if ok else "HTTP/1.1 502 Bad Gateway",
                    f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8", f"Content-Length: {len(body)}",
                    "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- KMPlayer Cmd ---
        if target_path.startswith("/__kmremote_cmd__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            c = (params.get("c", [""])[0] or "").strip().lower()
            allowed = {"volup","voldown","seekf","seekb","fs","exit"}
            if c not in allowed:
                sendall_safe(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                conn.close()
                return
            ok, msg = send_cmd_to_windows(c)
            body = (msg if ok else ("ERR: " + msg)).encode("utf-8", errors="ignore")
            hdrs = ["HTTP/1.1 200 OK" if ok else "HTTP/1.1 502 Bad Gateway",
                    f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8", f"Content-Length: {len(body)}",
                    "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- PC folder listing proxy (for copy-destination picker) ---
        if target_path.startswith("/__listdir_pc__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            d = (params.get("d", [""])[0] or "").strip()
            data, errmsg = fetch_windows_dir(d)
            if data is None:
                body = errmsg.encode("utf-8", errors="ignore")
                hdrs = ["HTTP/1.1 502 Bad Gateway",
                        f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8",
                        f"Content-Length: {len(body)}", "Connection: close", "", ""]
            else:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                hdrs = ["HTTP/1.1 200 OK",
                        f"Date: {http_date()}", "Content-Type: application/json; charset=utf-8",
                        f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Copy to PC: start background copy ---
        if target_path.startswith("/__copystart__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            href = (params.get("href", [""])[0] or "").strip()
            dest = (params.get("dest", [""])[0] or "").strip()
            name = os.path.basename(params.get("name", [""])[0] or "")
            force = (params.get("force", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes", "on")
            if not href.startswith("/") or not name or not dest:
                sendall_safe(conn, b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                conn.close()
                return
            ok, msg = start_copy_on_windows(href, dest, name, force)
            if ok:
                body = json.dumps({"ok": True, "token": msg}).encode("utf-8")
                code = "HTTP/1.1 200 OK"
                ctype = "application/json; charset=utf-8"
            else:
                body = msg.encode("utf-8", errors="ignore")
                code = "HTTP/1.1 409 Conflict" if msg == "EXISTS" else "HTTP/1.1 502 Bad Gateway"
                ctype = "text/plain; charset=utf-8"
            hdrs = [code, f"Date: {http_date()}", f"Content-Type: {ctype}",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Copy to PC: progress state proxy ---
        if target_path.startswith("/__copystate__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            t = (params.get("t", [""])[0] or "").strip()
            data, msg = get_copy_state_from_windows(t)
            if data is None:
                body = json.dumps({"status": "error", "error": msg}).encode("utf-8")
                code = "HTTP/1.1 502 Bad Gateway"
            else:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                code = "HTTP/1.1 200 OK"
            hdrs = [code, f"Date: {http_date()}", "Content-Type: application/json; charset=utf-8",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Copy to PC: cancel proxy ---
        if target_path.startswith("/__copycancel__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            t = (params.get("t", [""])[0] or "").strip()
            ok, msg = cancel_copy_on_windows(t)
            body = (msg if ok else ("ERR: " + msg)).encode("utf-8", errors="ignore")
            hdrs = ["HTTP/1.1 200 OK" if ok else "HTTP/1.1 502 Bad Gateway",
                    f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        # --- Copy file to PC proxy (sync fallback) ---
        if target_path.startswith("/__copy__") and method == "GET":
            params = parse_qs(query_str or "", keep_blank_values=False)
            href = (params.get("href", [""])[0] or "").strip()
            dest = (params.get("dest", [""])[0] or "").strip()
            name = os.path.basename(params.get("name", [""])[0] or "")
            force = (params.get("force", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes", "on")
            if not href.startswith("/") or not name or not dest:
                body = b"BAD_REQUEST"
                hdrs = ["HTTP/1.1 400 Bad Request",
                        f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8",
                        f"Content-Length: {len(body)}", "Connection: close", "", ""]
                sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
                sendall_safe(conn, body)
                conn.close()
                return
            ok, msg = send_copy_to_windows(href, dest, name, force)
            code = "HTTP/1.1 409 Conflict" if msg == "EXISTS" else ("HTTP/1.1 200 OK" if ok else "HTTP/1.1 502 Bad Gateway")
            body = msg.encode("utf-8", errors="ignore")
            hdrs = [code,
                    f"Date: {http_date()}", "Content-Type: text/plain; charset=utf-8",
                    f"Content-Length: {len(body)}", "Connection: close", "", ""]
            sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8"))
            sendall_safe(conn, body)
            conn.close()
            return

        path_only = unquote(target_path.lstrip("/"))
        fs_path = os.path.normpath(os.path.join(ROOT, path_only)) if path_only else ROOT

        try:
            if os.path.commonpath([os.path.abspath(fs_path), os.path.abspath(ROOT)]) != os.path.abspath(ROOT):
                sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                conn.close()
                return
        except Exception:
            sendall_safe(conn, b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            conn.close()
            return

        ui = get_ui_state_from_cookies(headers)

        if os.path.isdir(fs_path):
            body = list_directory(fs_path, "/" + path_only if path_only else "/", ui)
            hdrs = ["HTTP/1.1 200 OK", f"Date: {http_date()}", "Content-Type: text/html; charset=utf-8",
                    f"Content-Length: {len(body)}", "Cache-Control: no-cache", "Connection: close", "", ""]
            if not sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8")):
                conn.close()
                return
            if method == "GET": sendall_safe(conn, body)
            conn.close()
            return

        if os.path.isfile(fs_path):
            serve_file(conn, fs_path, method, headers)
            conn.close()
            return

        body = "<h3>404 Not Found</h3>".encode("utf-8")
        hdrs = ["HTTP/1.1 404 Not Found", f"Date: {http_date()}", "Content-Type: text/html; charset=utf-8",
                f"Content-Length: {len(body)}", "Connection: close", "", ""]
        sendall_safe(conn, ("\r\n".join(hdrs)).encode("utf-8") + body)
    except Exception as e:
        try: print("⚠️ Error with", addr, ":", e)
        except Exception: pass
    finally:
        try: conn.shutdown(socket.SHUT_RDWR)
        except Exception: pass
        conn.close()

# ---------------- Main loop ----------------
def auto_open_phone_browser():
    time.sleep(0.8)
    url = f"http://127.0.0.1:{PORT}/"
    devnull = subprocess.DEVNULL
    if _shutil.which("termux-open-url"):
        try:
            subprocess.run(["termux-open-url", url], stdout=devnull, stderr=devnull, timeout=15)
        except Exception:
            pass
    else:
        try: webbrowser.open(url)
        except Exception: pass

def serve_forever():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try: sock.bind((HOST, PORT))
    except OSError:
        print(f"⚠️ Port {PORT} busy. Kill previous myfile.py processes and retry.")
        sys.exit(1)
    sock.listen(8)
    ip = get_local_ip()
    print(f"🚀 Server running at: http://{ip}:{PORT}/")
    print(f"📂 Root folder: {ROOT}")
    print(f"🖥️ Windows receiver auto-discovery: scanning {', '.join(receiver_scan_bases() or ['no-subnet'])} on port {WIN_RECEIVER_PORT}")

    threading.Thread(target=auto_open_phone_browser, daemon=True).start()

    try:
        while True:
            conn, addr = sock.accept()
            t = threading.Thread(target=handle_client, args=(conn, addr), daemon=True)
            t.start()
    except KeyboardInterrupt:
        print("\n🛑 Server stopped")
    finally:
        sock.close()

if __name__ == "__main__":
    serve_forever()
