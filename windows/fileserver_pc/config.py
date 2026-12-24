import logging
import os
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_NAME


def data_dir() -> Path:
    override = os.environ.get("FILESERVER_PC_DATA")
    if override:
        base = Path(override)
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / APP_NAME
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def setup_logging(name: str = "fileserver_pc") -> logging.Logger:
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logging.getLogger(name)
    log_path = data_dir() / "receiver.log"
    handler = RotatingFileHandler(log_path, maxBytes=1_048_576, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    return logging.getLogger(name)
