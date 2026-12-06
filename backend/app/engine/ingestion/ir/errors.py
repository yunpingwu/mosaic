"""摄入流水线的领域异常。

异常只表达「可预期的业务失败」；未知异常继续向上抛，由调用方记录堆栈。
"""

from __future__ import annotations


class IngestionError(Exception):
    """摄入流水线业务异常基类。"""


class ParseError(IngestionError):
    """parser 无法解析该文件，或 IR 不满足不变量。"""
