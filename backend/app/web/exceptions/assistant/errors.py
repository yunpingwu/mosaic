"""问答助手域异常：产物读取、分享与分叉。"""

from __future__ import annotations

from app.web.exceptions.base import AppError


class AssistantError(AppError):
    """助手产物类错误统一 400。"""

    status_code = 400
    code = "assistant_error"


class InvalidArtifactPath(AssistantError):
    code = "invalid_artifact_path"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ArtifactNotFound(AppError):
    status_code = 404
    code = "artifact_not_found"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ArtifactPreviewUnavailable(AppError):
    status_code = 503
    code = "artifact_preview_unavailable"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class SessionNotFound(AppError):
    status_code = 404
    code = "session_not_found"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ShareNotFound(AppError):
    status_code = 404
    code = "share_not_found"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class InvalidShareSelection(AssistantError):
    code = "invalid_share_selection"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class InvalidForkTarget(AssistantError):
    code = "invalid_fork_target"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class InvalidTrimSelection(AssistantError):
    code = "invalid_trim_selection"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class SessionBusy(AppError):
    status_code = 409
    code = "session_busy"

    def __init__(self, message: str) -> None:
        super().__init__(message)
