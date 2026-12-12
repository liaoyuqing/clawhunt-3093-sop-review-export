"""请求/响应模型（Pydantic v2）。

`from`/`to` 是 Python 关键字，因此字段名用 `date_from`/`date_to`，
对外仍以别名 `from`/`to` 收发（`populate_by_name=True` 允许两种写法）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.export.renderer import SUPPORTED_FORMATS


class ExportCreateRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    template_id: Annotated[int | str, Field(description="SOP 模板 ID（必填）")]
    version_no: Annotated[str | None, Field(default=None, description="模板版本号（可选）")]
    date_from: Annotated[datetime, Field(alias="from", description="统计开始时间")]
    date_to: Annotated[datetime, Field(alias="to", description="统计结束时间")]
    format: Annotated[Literal["xlsx", "csv"], Field(description="导出格式")] = "xlsx"

    @field_validator("template_id")
    @classmethod
    def _template_id_not_blank(cls, value: int | str) -> str:
        text = str(value).strip()
        if not text:
            raise ValueError("template_id 不能为空")
        return text

    @field_validator("version_no")
    @classmethod
    def _version_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @model_validator(mode="after")
    def _check_range(self) -> "ExportCreateRequest":
        if self.date_from > self.date_to:
            raise ValueError("from 不能晚于 to")
        return self

    @property
    def normalized_format(self) -> str:
        assert self.format in SUPPORTED_FORMATS
        return self.format


class ExportAcceptedResponse(BaseModel):
    export_id: str
    status: str
    format: str
    template_id: str
    version_no: str | None
    date_from: datetime
    date_to: datetime
    estimated_rows: int
    row_limit: int
    status_url: str


class ExportStatusResponse(BaseModel):
    export_id: str
    status: str
    format: str
    template_id: str
    version_no: str | None
    date_from: datetime
    date_to: datetime
    estimated_rows: int
    rows: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    failure_code: str | None = None
    failure_reason: str | None = None
    file_name: str | None = None
    file_size_bytes: int = 0
    download_url: str | None = None
    download_expires_at: datetime | None = None
    download_expires_in_seconds: int | None = None
    download_expired: bool = False
    row_limit: int


class ErrorResponse(BaseModel):
    code: str
    message: str
    details: dict | None = None
