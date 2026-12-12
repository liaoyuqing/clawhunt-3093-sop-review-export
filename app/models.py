"""业务表模型。

统一约定（需求原文）：业务表含 id(UUID)、org_id、site_id、created_at、created_by、
updated_at、deleted_at（软删除）；金额以「分」存整数（本单无金额字段）。

注意：`sop_instances` 里刻意保留了上游（S3-SOP / 会员中台）会有的
手机号与证件号列，用来证明导出白名单 *没有* 选中它们 —— 见
`app/export/columns.py` 与 `tests/test_ac4_no_pii.py`。这不是真实数据。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """朴素 UTC 时间（表里统一存 UTC，展示层再本地化）。"""

    return datetime.now(timezone.utc).replace(tzinfo=None)


def new_uuid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class AuditMixin:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    org_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    site_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), default=utcnow, nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(), default=utcnow, onupdate=utcnow, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class SopTemplate(AuditMixin, Base):
    """SOP 模板（来自 S3-SOP）。"""

    __tablename__ = "sop_templates"

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    current_version: Mapped[str] = mapped_column(String(32), nullable=False, default="v1")


class SopInstance(AuditMixin, Base):
    """SOP 执行实例。"""

    __tablename__ = "sop_instances"

    template_id: Mapped[str] = mapped_column(String(36), ForeignKey("sop_templates.id"), index=True)
    version_no: Mapped[str] = mapped_column(String(32), nullable=False, default="v1")
    site_name: Mapped[str] = mapped_column(String(120), nullable=False)  # 会所
    owner_role: Mapped[str] = mapped_column(String(64), nullable=False)  # 负责人角色
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="running")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_timeout: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # —— 以下两列模拟上游 PII，导出白名单绝不选取（AC4）——
    member_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    member_id_card: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (Index("ix_sop_instances_template_created", "template_id", "created_at"),)


class SopInstanceStep(AuditMixin, Base):
    """SOP 步骤执行明细。"""

    __tablename__ = "sop_instance_steps"

    instance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sop_instances.id"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_role: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)  # done/timeout/skipped/running
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_timeout: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_skipped: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    skip_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    timeout_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (Index("ix_sop_steps_instance_seq", "instance_id", "seq"),)


EXPORT_STATUS_QUEUED = "queued"
EXPORT_STATUS_RUNNING = "running"
EXPORT_STATUS_DONE = "done"
EXPORT_STATUS_FAILED = "failed"
ACTIVE_STATUSES = (EXPORT_STATUS_QUEUED, EXPORT_STATUS_RUNNING)


class SopExportJob(AuditMixin, Base):
    """导出任务（状态机 queued -> running -> done|failed）。"""

    __tablename__ = "sop_export_jobs"

    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    template_id: Mapped[str] = mapped_column(String(36), nullable=False)
    version_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    date_from: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    date_to: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    export_format: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=EXPORT_STATUS_QUEUED)

    estimated_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_exported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text(), nullable=True)

    object_key: Mapped[str | None] = mapped_column(String(400), nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    download_expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    __table_args__ = (Index("ix_sop_export_jobs_user_status", "user_id", "status"),)
