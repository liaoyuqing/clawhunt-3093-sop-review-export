"""领域错误：统一错误码，供 API 与后台任务复用。"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """带 HTTP 语义的业务异常。"""

    status_code: int = 400
    code: str = "BAD_REQUEST"
    message: str = "请求无法处理"

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.status_code = status_code or self.status_code
        self.details = details or {}
        super().__init__(self.message)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.details:
            payload["details"] = self.details
        return payload


class ExportTooLarge(DomainError):
    """单次导出行数超过上限 —— 需求要求返回 422 并提示缩小时间范围。"""

    status_code = 422
    code = "EXPORT_TOO_LARGE"

    def __init__(self, estimated_rows: int, row_limit: int) -> None:
        super().__init__(
            f"本次导出预计 {estimated_rows} 行，超过单次上限 {row_limit} 行，请缩小时间范围后重试。",
            details={"estimated_rows": estimated_rows, "row_limit": row_limit},
        )


class TooManyConcurrentExports(DomainError):
    """同一用户进行中的导出任务已达上限。"""

    status_code = 429
    code = "TOO_MANY_CONCURRENT_EXPORTS"

    def __init__(self, limit: int, active: int, retry_after_seconds: int = 30) -> None:
        super().__init__(
            f"同一用户同时最多 {limit} 个进行中的导出任务，当前已有 {active} 个，请等待任务完成后再提交。",
            details={
                "limit": limit,
                "active": active,
                "retry_after_seconds": retry_after_seconds,
            },
        )


class ExportNotFound(DomainError):
    status_code = 404
    code = "EXPORT_NOT_FOUND"


class ExportForbidden(DomainError):
    status_code = 403
    code = "EXPORT_FORBIDDEN"


class DownloadLinkExpired(DomainError):
    status_code = 410
    code = "DOWNLOAD_LINK_EXPIRED"


class DownloadLinkInvalid(DomainError):
    status_code = 403
    code = "DOWNLOAD_LINK_INVALID"


class PermissionDenied(DomainError):
    status_code = 403
    code = "PERMISSION_DENIED"


class InvalidRequest(DomainError):
    status_code = 422
    code = "INVALID_REQUEST"
