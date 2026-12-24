import concurrent.futures
import ctypes
import http.client
import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
from urllib.parse import urlencode, urlsplit

from . import PHONE_PORT
from .config import data_dir

logger = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PhoneNotFound(Exception):
    pass


class SendError(Exception):
    pass


def normalize_dest(dest: str) -> str:
    value = (dest or "/").replace("\\", "/")
    if not value.startswith("/"):
        value = "/" + value
    if not value.endswith("/"):
        value += "/"
    return value


def parse_server(value: str):
    raw = (value or "").strip()
    if not raw:
        raise ValueError("empty server")
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urlsplit(raw)
    host = parsed.hostname
    if not host or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("invalid server")
    port = parsed.port or PHONE_PORT
    if not (1 <= port <= 65535):
        raise ValueError("invalid port")
    return host, port


def _format_server(host: str, port: int) -> str:
    return f"{host}:{port}"


def _load_config():
    path = data_dir() / "config.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config(config: dict):
    path = data_dir() / "config.json"
    temp = path.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    except Exception:
        logger.warning("Could not save sender config", exc_info=True)
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def _local_ip_strings():
    ips = set()
    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
        ips.update(addrs)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    for target in (("8.8.8.8", 80), ("1.1.1.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(target)
            ips.add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()
    if os.name == "nt" and len(ips) <= 1:
        try:
            result = subprocess.run(
                [
                    "powershell.exe", "-NoProfile", "-Command",
                    "Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue "
                    "| Select-Object -ExpandProperty IPAddress",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            for line in result.stdout.splitlines():
                value = line.strip()
                if value:
                    ips.add(value)
        except Exception:
            pass
    return ips


def local_scan_bases():
    ranked = []
    seen = set()
    for value in _local_ip_strings():
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            continue
        if ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_link_local:
            continue
        octets = str(ip).split(".")
        base = ".".join(octets[:3]) + "."
        if base in seen:
            continue
        seen.add(base)
        first, second = int(octets[0]), int(octets[1])
        if first == 192 and second == 168:
            rank = 0
        elif first == 10:
            rank = 1
        elif first == 172 and 16 <= second <= 31:
            rank = 2
        else:
            rank = 3
        ranked.append((rank, base))
    ranked.sort()
    return [base for _, base in ranked][:4]


def ping_phone(host: str, port: int = PHONE_PORT, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            request = (
                f"GET /__hi__ HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(request)
            data = b""
            while len(data) < 2048:
                chunk = sock.recv(2048 - len(data))
                if not chunk:
                    break
                data += chunk
                if b"\r\n\r\n" in data:
                    _, body = data.split(b"\r\n\r\n", 1)
                    if body.strip() == b"OK":
                        return True
        if b"\r\n\r\n" not in data:
            return False
        header, body = data.split(b"\r\n\r\n", 1)
        parts = header.split(b"\r\n", 1)[0].split()
        return len(parts) >= 2 and parts[1] == b"200" and body.strip() == b"OK"
    except Exception:
        return False


def discover_phone(port: int = PHONE_PORT):
    bases = local_scan_bases()
    logger.info("Scanning phone server on port %s, bases=%s", port, bases)
    tasks = {}
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=128)
    try:
        for base in bases:
            for index in range(1, 255):
                host = base + str(index)
                tasks[executor.submit(ping_phone, host, port)] = host
        for future in concurrent.futures.as_completed(tasks):
            try:
                if future.result():
                    host = tasks[future]
                    for pending in tasks:
                        pending.cancel()
                    return _format_server(host, port)
            except Exception:
                continue
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return None


def find_phone(phone: str = "", port: int = PHONE_PORT):
    if phone:
        host, resolved_port = parse_server(phone)
        return _format_server(host, resolved_port)
    config = _load_config()
    cached = config.get("last_phone")
    if cached:
        try:
            host, resolved_port = parse_server(cached)
            if ping_phone(host, resolved_port, timeout=0.6):
                logger.info("Reusing cached phone %s:%s", host, resolved_port)
                return _format_server(host, resolved_port)
        except ValueError:
            pass
    found = scan_phone(port)
    if found:
        config["last_phone"] = found
        _save_config(config)
        logger.info("Phone found at %s", found)
        return found
    return None


def upload_file(server: str, path: str, dest: str, timeout: float = 900.0, progress=None):
    if not os.path.isfile(path):
        raise SendError("file not found")
    host, port = parse_server(server)
    name = os.path.basename(path)
    size = os.path.getsize(path)
    request_path = "/__upload__?" + urlencode({"p": dest, "name": name})
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.putrequest("POST", request_path)
        connection.putheader("Content-Type", "application/octet-stream")
        connection.putheader("Content-Length", str(size))
        connection.putheader("Connection", "close")
        connection.endheaders()
        sent = 0
        with open(path, "rb") as source:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                connection.send(chunk)
                sent += len(chunk)
                if progress:
                    progress(sent, size)
        response = connection.getresponse()
        body = response.read(1024)
        if response.status != 200 or body.strip() != b"OK":
            detail = body.decode("utf-8", errors="ignore").strip()
            raise SendError(f"receiver returned HTTP {response.status}: {detail}")
        if progress:
            progress(size, size)
    finally:
        connection.close()
    return name


def send_paths(paths, dest: str = "/", phone: str = "", server: str = None, progress=None):
    dest = normalize_dest(dest)
    if server is None:
        server = find_phone(phone)
        if not server:
            raise PhoneNotFound("Phone server not found on LAN (port 8000)")
    sent = []
    failed = []
    for path in paths:
        try:
            name = upload_file(server, path, dest, progress=progress)
            sent.append(path)
            logger.info("Sent %s -> %s %s", name, server, dest)
        except Exception as exc:
            failed.append((path, str(exc)))
            logger.error("Send failed for %s: %s", path, exc)
    return sent, failed


def _show_error(message: str):
    logger.error("Sender error: %s", message)
    if os.name == "nt":
        try:
            user32 = ctypes.windll.user32
            user32.MessageBoxW(None, message, "File Server PC", 0x10)
        except Exception:
            pass
    else:
        print(message, file=sys.stderr)


def run_send(paths, dest: str = "/", phone: str = "") -> int:
    if not paths:
        _show_error("No files were selected.")
        return 2
    try:
        sent, failed = send_paths(list(paths), dest=dest, phone=phone)
    except PhoneNotFound as exc:
        _show_error(str(exc))
        return 1
    except Exception as exc:
        _show_error(str(exc))
        return 1
    if failed:
        lines = [f"Sent: {len(sent)} file(s)", f"Failed: {len(failed)} file(s)"]
        for path, reason in failed[:5]:
            lines.append(f"- {os.path.basename(path)}: {reason}")
        if len(failed) > 5:
            lines.append(f"... and {len(failed) - 5} more")
        _show_error("\n".join(lines))
        return 1
    return 0
