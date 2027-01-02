"""只向模型提供附件名称、状态和可读标识。"""

from app.engine.core.safety import wrap_untrusted


def attachment_manifest(refs: list[dict]) -> str:
    lines: list[str] = []
    for index, ref in enumerate(refs, start=1):
        pages = f"，{ref['pages']} 页" if ref.get("pages") else ""
        lines.append(
            f"{index}. 《{str(ref.get('filename') or '')[:160]}》"
            f"（{ref.get('kind', '')}，{ref.get('status', '')}{pages}，id={ref['attachment_id']}）"
        )
    return wrap_untrusted("\n".join(lines), "文件清单")
