"""本机 Worker 协议。每个连接提交一个任务，先排队，获准后才传输文件内容。"""

import json
import os
from dataclasses import dataclass

MIB = 1024 * 1024
LOG_LIMIT = 16 * 1024
OUTPUT_LIMIT = 20 * MIB
QUEUE_SECONDS = 90


class SandboxBusy(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    code: int
    outputs: dict[str, bytes]
    log: str
    truncated: bool
    wall_seconds: float
    metrics: dict


def address():
    return os.environ.get("MOSAIC_SANDBOX_SOCKET", "/run/mosaic-sandbox/worker.sock")


def send(sock, data):
    sock.sendall(json.dumps(data, ensure_ascii=False, allow_nan=False).encode() + b"\n")


def receive(stream):
    line = stream.readline(128 * 1024)
    if not line.endswith(b"\n"):
        raise ValueError("沙箱连接中断或消息过长")
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("沙箱消息无效")
    return data


def validate(user_id, timeout, code_size, inputs, outputs):
    if not isinstance(user_id, str) or not 0 < len(user_id) <= 128 or not 0 < timeout <= 90:
        raise ValueError("用户或执行时间无效")
    if type(code_size) is not int or not 0 <= code_size <= 128 * 1024 or not isinstance(inputs, dict) or len(inputs) > 32 or "main.py" in inputs:
        raise ValueError("脚本或输入清单无效")
    if any(type(n) is not int or n < 0 for n in inputs.values()) or sum(inputs.values()) > 64 * MIB:
        raise ValueError("输入超过 64 MiB")
    if not isinstance(outputs, (list, tuple)) or len(outputs) > 5 or len(set(outputs)) != len(outputs):
        raise ValueError("输出数量或名称无效")
    for name in (*inputs, *outputs):
        if (
            not isinstance(name, str)
            or not name
            or "/" in name
            or "\\" in name
            or name.startswith((".", "-"))
            or len(name.encode()) > 200
            or any(ord(c) < 32 for c in name)
        ):
            raise ValueError("仅支持单层文件名")
