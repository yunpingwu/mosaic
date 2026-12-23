"""项目内固定路径常量：web 与 assistant 共用，避免 web 反向依赖助手工具。"""

from pathlib import Path, PurePath

# 文件落盘根目录：任务文件落在 {MATERIAL_ROOT}/u{user_id}/{task_id}/ 下
MATERIAL_ROOT = Path(__file__).resolve().parents[3] / "assistant"

# 知识库上传根目录：{UPLOAD_ROOT}/{owner_id}/{kb_id}/{task_id}/{files,work}
UPLOAD_ROOT = Path(__file__).resolve().parents[3] / "uploads"

# 聊天会话附件根目录：{CHAT_UPLOAD_ROOT}/{user_id}/{session_id}/{attachment_id}/
# 与知识库上传分开：附件只服务当前会话，不自动入库，TTL 清理也更安全。
CHAT_UPLOAD_ROOT = UPLOAD_ROOT / "chat"

# 会话归档根目录：{THREAD_ARCHIVE_ROOT}/{user_id}/{session_id}.jsonl
# 轮边界压缩后把旧消息移出 checkpoint，回显从归档补齐；运行数据，不入库。
THREAD_ARCHIVE_ROOT = Path(__file__).resolve().parents[3] / "data" / "thread_archives"


WORD_SOURCES = ".artifacts"


def is_word_source(path: PurePath) -> bool:
    """任务内源文件仅允许结构化文档工具访问，兼容大小写不敏感文件系统。"""
    return any(part.casefold() == WORD_SOURCES for part in path.parts)
