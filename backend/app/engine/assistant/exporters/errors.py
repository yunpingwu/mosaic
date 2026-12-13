"""导出/转换共用的错误类型。

单独成模块，避免 ``convert`` 与 ``office_pdf`` 互相 import 形成环；
工具层只需认 ``ExportError``，不关心它来自哪条转换链路。
"""

from __future__ import annotations


class ExportError(ValueError):
    """导出参数/环境不满足（客户端可修正或需要服务器能力）。"""
