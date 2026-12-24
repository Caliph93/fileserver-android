from ipaddress import ip_address
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ALLOWED_PHONE_PORTS = {8000}


def _lan_ip(value: str) -> bool:
    try:
        ip = ip_address(value)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback)


def remote_allowed(client_ip: str) -> bool:
    return _lan_ip(client_ip)


def url_allowed(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in ALLOWED_PHONE_PORTS:
        return False
    return bool(parsed.hostname and _lan_ip(parsed.hostname))


def open_lan_url(url: str, timeout: float = 30.0):
    if not url_allowed(url):
        raise ValueError("BAD_URL")
    request = Request(url, headers={"User-Agent": "FileServerPC/1.0"})
    response = urlopen(request, timeout=timeout)
    try:
        if not url_allowed(response.geturl()):
            raise ValueError("BAD_REDIRECT")
    except Exception:
        response.close()
        raise
    return response
