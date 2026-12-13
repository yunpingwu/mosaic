"""Office/Markdown 产物转 PDF：LibreOffice 适配。

单独成模块：``export_artifact`` 与后续预览、视觉检查都复用同一入口；
没有 ``soffice`` 时抛 ``ExportError``，由工具层转成能力提示，不静默失败。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from app.engine.assistant.exporters.errors import ExportError


def to_pdf(
    source: Path,
    output: Path,
    *,
    profile_dir: Path | None = None,
    timeout_seconds: int = 120,
) -> None:
    """用 headless LibreOffice 把 source 转成 PDF，写到 output。

    ``profile_dir`` 用于并发预览：每次转换给独立 UserInstallation，避免多个
    soffice 抢同一个 profile 锁。导出工具不传时沿用默认 profile。
    """
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ExportError(
            "服务器未安装 LibreOffice，暂不能导出 PDF；可先导出 docx/pptx/xlsx，或在运行环境安装 soffice"
        )
    with tempfile.TemporaryDirectory(prefix="export-pdf-") as tmp:
        command = [soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nologo"]
        if profile_dir is not None:
            command.append(f"-env:UserInstallation={profile_dir.resolve().as_uri()}")
        command += ["--convert-to", "pdf", "--outdir", tmp, str(source)]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExportError(f"LibreOffice 转 PDF 超时（>{timeout_seconds}s）") from exc
        produced = Path(tmp) / f"{source.stem}.pdf"
        if result.returncode != 0 or not produced.is_file():
            detail = (result.stderr or result.stdout or "").strip()[-300:]
            raise ExportError(f"LibreOffice 转 PDF 失败: {detail or '未生成文件'}")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(produced), str(output))
