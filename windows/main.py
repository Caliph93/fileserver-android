import argparse
import ctypes
import logging
import os
import sys
import time

from fileserver_pc import RECEIVER_PORT, VERSION
from fileserver_pc.config import setup_logging
from fileserver_pc.receiver import create_server
from fileserver_pc.sender import run_send

_MUTEX_HANDLE = None


def ensure_single_instance() -> bool:
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, r"Local\FileServerPC_Receiver")
    if not handle:
        return True
    if ctypes.get_last_error() == 183:
        return False
    _MUTEX_HANDLE = handle
    return True


def run_background() -> int:
    logger = setup_logging()
    if not ensure_single_instance():
        logger.info("Receiver is already running; exiting duplicate instance")
        return 0
    server = None
    last_error = None
    for _ in range(6):
        try:
            server = create_server(RECEIVER_PORT)
            break
        except OSError as exc:
            last_error = exc
            logger.warning("Receiver port %s not ready: %s", RECEIVER_PORT, exc)
            time.sleep(1.0)
    if server is None:
        logger.error("Could not bind receiver port %s: %s", RECEIVER_PORT, last_error)
        return 1
    try:
        from fileserver_pc.media import find_kmplayer, find_wmplayer

        logger.info(
            "Receiver listening on 0.0.0.0:%s (KMPlayer=%s, WMP=%s)",
            RECEIVER_PORT,
            find_kmplayer(),
            find_wmplayer(),
        )
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        logger.info("Receiver stopped")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="FileServerPC")
    parser.add_argument("--background", action="store_true", help="run hidden receiver")
    parser.add_argument("--send", action="store_true", help="send files to phone")
    parser.add_argument("--dest", default="/", help="destination folder on phone")
    parser.add_argument("--phone", default="", help="explicit phone IP[:port]")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("paths", nargs="*")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(VERSION)
        return 0
    if args.send:
        setup_logging()
        return run_send(args.paths, dest=args.dest, phone=args.phone)
    return run_background()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        logging.basicConfig()
        logging.exception("Fatal error")
        sys.exit(1)
