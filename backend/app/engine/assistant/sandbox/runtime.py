"""Worker 通过镜像和限额自检后才创建套接字。"""

import os
from pathlib import Path

from .wire import address


def _probe() -> bool:
    return os.access(address(), os.W_OK) and Path(address()).is_socket()


def enabled() -> bool:
    return os.getenv("MOSAIC_PYTHON_SANDBOX", "").lower() in {"1", "true"} and _probe()
