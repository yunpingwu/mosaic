"""预览只运行固定的转换脚本，不授权模型执行代码，也不在宿主启动 LibreOffice。"""

from pathlib import Path

from app.engine.assistant.exporters.errors import ExportError
from app.engine.assistant.sandbox import runner

_CONVERT = """
import subprocess
from pathlib import Path
source, = Path('/input').glob('preview.*')
subprocess.run(['soffice', '--headless', '--norestore', '--nodefault', '--nologo',
                '--convert-to', 'pdf', '--outdir', '/output', str(source)], check=True)
"""


def to_pdf(source: Path, output: Path, *, user_id: int) -> None:
    try:
        result = runner.run_python(
            source.parent,
            _CONVERT,
            user_id=str(user_id),
            inputs={f"preview{source.suffix.lower()}": source},
            outputs=("preview.pdf",),
        )
    except runner.SandboxBusy as exc:
        raise ExportError("预览沙箱繁忙，请稍后重试或下载原文件。") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise ExportError("预览沙箱不可用，请检查镜像、运行时和文件大小。") from exc
    if result.code or not result.outputs.get("preview.pdf"):
        raise ExportError("沙箱内 LibreOffice 转换失败，请下载原文件。")
    output.write_bytes(result.outputs["preview.pdf"])
