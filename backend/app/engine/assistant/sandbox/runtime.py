"""显式启用后，在进程内用固定脚本验证镜像、限额和挂载可用。"""

import os
import subprocess
from functools import lru_cache
from pathlib import Path

from app.engine.assistant.sandbox import runner


@lru_cache(maxsize=1)
def _probe() -> bool:
    try:
        result = runner.run_python(
            Path.cwd(),
            "import docx, pptx, openpyxl, xlsxwriter, pypdf, reportlab, PIL, pandas, matplotlib, shutil; "
            "assert shutil.which('soffice'); print('ready')",
            timeout=12,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False
    return result.code == 0 and result.log.strip() == "ready"


def enabled() -> bool:
    return os.getenv("MOSAIC_PYTHON_SANDBOX", "").lower() in {"1", "true"} and _probe()
