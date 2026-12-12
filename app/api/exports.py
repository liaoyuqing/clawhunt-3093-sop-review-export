"""`/api/sop-review/exports` 路由。

对外契约（需求原文）：
- `POST /api/sop-review/exports` -> 202 + export_id；
- `GET  /api/sop-review/exports/{id}` -> queued / running / done / failed + 失败原因 + 下载链接；
- `GET  /api/sop-review/exports/download` -> 本地存储后端用的签名下载入口（对象存储部署时不用走这里）。
"""

from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response

from app.deps import CurrentUser, get_current_user
from app.export.renderer import CSV_ZIP_MIME, XLSX_MIME
from app.export.schemas import ExportAcceptedResponse, ExportCreateRequest, ExportStatusResponse

router = APIRouter(prefix="/api/sop-review", tags=["SOP 复盘导出"])

_MIME_BY_SUFFIX = {".xlsx": XLSX_MIME, ".zip": CSV_ZIP_MIME}
_ASCII_FALLBACK_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _content_disposition(file_name: str) -> str:
    """ascii 回退 + RFC 5987 filename*；CR/LF/引号在回退里剔除，编码后不可能注入。"""

    fallback = _ASCII_FALLBACK_RE.sub("_", file_name).strip("._-") or "download"
    encoded = quote(file_name, safe="")
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'


def _service(request: Request):
    return request.app.state.export_service


@router.post(
    "/exports",
    status_code=202,
    response_model=ExportAcceptedResponse,
    summary="提交复盘数据包导出任务",
)
def create_export(
    payload: ExportCreateRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> ExportAcceptedResponse:
    result = _service(request).submit(user, payload)
    return ExportAcceptedResponse(**result)


@router.get("/exports/download", summary="签名下载入口（本地存储后端）")
def download_export(
    request: Request,
    key: str = Query(..., description="对象 key"),
    exp: int = Query(..., description="过期时间（epoch 秒）"),
    org_id: str = Query(..., description="令牌所属租户（参与签名）"),
    site_id: str = Query(default="", description="令牌所属门店（参与签名，可为空）"),
    sig: str = Query(..., description="HMAC 签名"),
) -> Response:
    data, file_name = _service(request).download(key, exp, sig, org_id, site_id)
    suffix = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    media_type = _MIME_BY_SUFFIX.get(suffix, "application/octet-stream")
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition(file_name),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/exports/{export_id}",
    response_model=ExportStatusResponse,
    summary="查询导出任务状态与下载链接",
)
def get_export(
    export_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> ExportStatusResponse:
    return ExportStatusResponse(**_service(request).status(user, export_id))
