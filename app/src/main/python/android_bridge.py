import json
import socket
import threading

import fileserver

DEFAULT_ROOT = "/storage/emulated/0"
CANDIDATE_PORTS = (8000, 8080, 8001, 8002, 8003)

_server_sock = None
_server_thread = None
_current_port = None
_stop_event = threading.Event()


def _reset_url_cache():
    try:
        fileserver._SERVER_URLS_CACHE["urls"] = None
        fileserver._SERVER_URLS_CACHE["ts"] = 0.0
    except Exception:
        pass


def _accept_loop(sock):
    while not _stop_event.is_set():
        try:
            conn, addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            threading.Thread(
                target=fileserver.handle_client,
                args=(conn, addr),
                daemon=True,
                name="fileserver-client",
            ).start()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
    try:
        sock.close()
    except Exception:
        pass


def start_server(root=None):
    global _server_sock, _server_thread, _current_port

    if _server_sock is not None:
        return json.dumps({
            "ok": True,
            "port": _current_port,
            "urls": fileserver.get_server_urls(),
        })

    fileserver.ROOT = root or DEFAULT_ROOT
    last_err = None

    for port in CANDIDATE_PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((fileserver.HOST, port))
        except OSError as exc:
            last_err = str(exc)
            sock.close()
            continue

        sock.listen(8)
        sock.settimeout(0.5)

        fileserver.PORT = port
        _reset_url_cache()
        _server_sock = sock
        _current_port = port
        _stop_event.clear()

        _server_thread = threading.Thread(
            target=_accept_loop,
            args=(sock,),
            daemon=True,
            name="fileserver-accept",
        )
        _server_thread.start()

        try:
            urls = fileserver.get_server_urls()
        except Exception:
            urls = ["http://127.0.0.1:%d/" % port]

        print("File server started at", ", ".join(urls), "root:", fileserver.ROOT)
        return json.dumps({"ok": True, "port": port, "urls": urls})

    return json.dumps({
        "ok": False,
        "error": last_err or "Could not bind to any port",
    })


def stop_server():
    global _server_sock, _server_thread, _current_port

    _stop_event.set()
    sock = _server_sock
    _server_sock = None
    _server_thread = None
    _current_port = None

    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass

    print("File server stopped")
    return True


def server_info():
    urls = []
    if _current_port is not None:
        _reset_url_cache()
        try:
            urls = fileserver.get_server_urls()
        except Exception:
            pass
    return json.dumps({
        "running": _server_sock is not None,
        "port": _current_port,
        "urls": urls,
    })
