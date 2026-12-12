"""导出服务：提交（校验 + 占席位 + 入队）、执行、查询状态、签发下载。

三条硬约束的落点：
- **AC2** 行数上限在 *提交时* 用 COUNT 判定（422，不建任务、不占席位），
  执行时再兜底一次（数据在提交与执行之间增长时置 failed，文件不落存储）；
- **AC3** 并发席位 = 数据库状态计数（权威） + Redis/Memory 计数器（快速路径），
  任务结束在 `finally` 释放；
- **链接 24 小时** 以任务完成时刻为起点固定下来，重复查询不会续期。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.deps import CurrentUser, require_export_permission
from app.errors import (
    DownloadLinkInvalid,
    ExportForbidden,
    ExportNotFound,
    ExportTooLarge,
    TooManyConcurrentExports,
)
from app.export.columns import SHEET_ORDER
from app.export.queries import ExportQuery, build_dataset, count_rows, total_rows
from app.export.renderer import render
from app.export.schemas import ExportCreateRequest
from app.export.storage import LocalStorage, StorageBackend, object_key
from app.models import (
    ACTIVE_STATUSES,
    EXPORT_STATUS_DONE,
    EXPORT_STATUS_FAILED,
    EXPORT_STATUS_QUEUED,
    EXPORT_STATUS_RUNNING,
    SopExportJob,
    utcnow,
)

logger = logging.getLogger(__name__)

STATUS_URL_TEMPLATE = "/api/sop-review/exports/{export_id}"


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


@dataclass
class ExportService:
    settings: Settings
    session_factory: sessionmaker[Session]
    storage: StorageBackend
    queue: object  # ExportQueue（避免循环导入，鸭子类型）
    limiter: object  # ConcurrencyLimiter

    # —— 提交 ——
    def submit(self, user: CurrentUser, payload: ExportCreateRequest) -> dict:
        require_export_permission(user)
        query = ExportQuery(
            org_id=user.org_id,
            template_id=payload.template_id,
            version_no=payload.version_no,
            date_from=payload.date_from,
            date_to=payload.date_to,
            site_ids=user.scoped_site_ids,
        )

        session = self.session_factory()
        reserved = False
        try:
            estimated = count_rows(session, query)
            if estimated > self.settings.row_limit:
                # 不建任务、不占席位 —— 需求要求「接口返回 422」
                raise ExportTooLarge(estimated, self.settings.row_limit)

            active = self._active_count(session, user.user_id)
            if active >= self.settings.max_active_jobs_per_user:
                raise TooManyConcurrentExports(self.settings.max_active_jobs_per_user, active)

            reserved = bool(
                self.limiter.reserve(user.user_id, self.settings.max_active_jobs_per_user)
            )
            if not reserved:
                active = self._active_count(session, user.user_id)
                raise TooManyConcurrentExports(self.settings.max_active_jobs_per_user, active)

            job = SopExportJob(
                org_id=user.org_id,
                site_id=None,
                created_by=user.user_id,
                updated_at=utcnow(),
                user_id=user.user_id,
                template_id=payload.template_id,
                version_no=payload.version_no,
                date_from=payload.date_from,
                date_to=payload.date_to,
                export_format=payload.format,
                status=EXPORT_STATUS_QUEUED,
                estimated_rows=estimated,
            )
            session.add(job)
            session.commit()
            session.refresh(job)
            export_id = job.id
            created = job.created_at
        except Exception:
            session.rollback()
            if reserved:
                self.limiter.release(user.user_id)
            raise
        finally:
            session.close()

        self.queue.enqueue(export_id)  # type: ignore[attr-defined]
        if self.settings.inline_sync:  # 演示/单测便利，生产不开
            self.run(export_id)

        return {
            "export_id": export_id,
            "status": EXPORT_STATUS_QUEUED,
            "format": payload.format,
            "template_id": payload.template_id,
            "version_no": payload.version_no,
            "date_from": _iso(payload.date_from),
            "date_to": _iso(payload.date_to),
            "estimated_rows": estimated,
            "row_limit": self.settings.row_limit,
            "status_url": STATUS_URL_TEMPLATE.format(export_id=export_id),
        }

    # —— 执行（worker 入口）——
    def run(self, export_id: str) -> None:
        session = self.session_factory()
        user_id: str | None = None
        try:
            job = session.get(SopExportJob, export_id)
            if job is None or job.deleted_at is not None:
                logger.warning("导出任务不存在，跳过：%s", export_id)
                return
            user_id = job.user_id
            if job.status != EXPORT_STATUS_QUEUED:
                logger.info("导出任务状态为 %s，跳过重复执行：%s", job.status, export_id)
                return

            job.status = EXPORT_STATUS_RUNNING
            job.started_at = utcnow()
            job.updated_at = utcnow()
            session.commit()

            try:
                self._generate(session, job)
            except Exception as exc:  # noqa: BLE001 - 任何失败都要落到 failed + 原因
                session.rollback()
                job = session.get(SopExportJob, export_id)
                assert job is not None
                job.status = EXPORT_STATUS_FAILED
                job.failure_code = str(getattr(exc, "code", None) or "EXPORT_FAILED")
                job.failure_reason = str(exc)[:2000] or exc.__class__.__name__
                job.object_key = None
                job.file_name = None
                job.file_size_bytes = 0
                job.download_expires_at = None
                job.finished_at = utcnow()
                job.updated_at = utcnow()
                session.commit()
                logger.exception("导出任务失败：%s", export_id)
        finally:
            session.close()
            if user_id is not None:
                self.limiter.release(user_id)  # type: ignore[attr-defined]

    def _generate(self, session: Session, job: SopExportJob) -> None:
        query = ExportQuery(
            org_id=job.org_id,
            template_id=job.template_id,
            version_no=job.version_no,
            date_from=job.date_from,
            date_to=job.date_to,
            site_ids=None,  # 提交时已按数据范围取数；任务内不再二次裁剪
        )
        dataset = build_dataset(session, query)
        for sheet in SHEET_ORDER:
            dataset.setdefault(sheet, [])
        rows = total_rows(dataset)

        if rows > self.settings.row_limit:
            exc = ExportTooLarge(rows, self.settings.row_limit)
            exc.code = "EXPORT_TOO_LARGE_AT_RUN"
            raise exc

        rendered = render(job.export_format, dataset, job.id)
        key = object_key(job.id, rendered.file_name)
        self.storage.put(key, rendered.data, rendered.content_type)

        finished = utcnow().replace(microsecond=0)
        job.status = EXPORT_STATUS_DONE
        job.rows_exported = rendered.rows
        job.object_key = key
        job.file_name = rendered.file_name
        job.file_size_bytes = rendered.size_bytes
        job.download_expires_at = finished + timedelta(seconds=self.settings.link_ttl_seconds)
        job.failure_code = None
        job.failure_reason = None
        job.finished_at = finished
        job.updated_at = finished
        session.commit()

    # —— 查询 ——
    def status(self, user: CurrentUser, export_id: str) -> dict:
        session = self.session_factory()
        try:
            job = session.get(SopExportJob, export_id)
        finally:
            session.close()
        self._assert_visible(job, user)
        return self.to_status(job)  # type: ignore[arg-type]

    def _assert_visible(self, job: SopExportJob | None, user: CurrentUser) -> None:
        if job is None or job.deleted_at is not None:
            raise ExportNotFound("导出任务不存在。")
        if job.org_id != user.org_id:
            raise ExportNotFound("导出任务不存在。")
        if job.user_id != user.user_id and not user.is_admin:
            raise ExportForbidden("无权查看其他用户的导出任务。")

    def to_status(self, job: SopExportJob) -> dict:
        now = utcnow()
        download_url = None
        expires_in = None
        expired = False
        if job.status == EXPORT_STATUS_DONE and job.object_key:
            if job.download_expires_at and job.download_expires_at <= now:
                expired = True
            else:
                remaining = int((job.download_expires_at - now).total_seconds()) if job.download_expires_at else None
                # 预签名不缓存到 DB：每次按「固定到期时刻」重算剩余秒数，保证不续期
                download_url, _ = self.storage.presign_get(
                    job.object_key,
                    max(1, remaining if remaining is not None else self.settings.link_ttl_seconds),
                    job.org_id,
                    job.site_id or "",
                    expires_at=job.download_expires_at,
                )
                expires_in = remaining

        return {
            "export_id": job.id,
            "status": job.status,
            "format": job.export_format,
            "template_id": job.template_id,
            "version_no": job.version_no,
            "date_from": job.date_from,
            "date_to": job.date_to,
            "estimated_rows": job.estimated_rows,
            "rows": job.rows_exported,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "failure_code": job.failure_code,
            "failure_reason": job.failure_reason,
            "file_name": job.file_name,
            "file_size_bytes": job.file_size_bytes,
            "download_url": download_url,
            "download_expires_at": job.download_expires_at,
            "download_expires_in_seconds": expires_in,
            "download_expired": expired,
            "row_limit": self.settings.row_limit,
        }

    # —— 下载（本地存储后端）——
    def download(
        self, key: str, exp: int, sig: str, org_id: str, site_id: str = ""
    ) -> tuple[bytes, str]:
        """先按 object_key 查任务归属，再验签；越权 key 签名再对也 403。"""

        if not isinstance(self.storage, LocalStorage):
            raise DownloadLinkInvalid(
                "当前部署使用对象存储预签名直连链接，请直接访问 download_url。"
            )
        session = self.session_factory()
        try:
            job = session.execute(
                select(SopExportJob).where(
                    SopExportJob.object_key == key,
                    SopExportJob.deleted_at.is_(None),
                )
            ).scalar_one_or_none()
        finally:
            session.close()
        if job is None:
            raise DownloadLinkInvalid("下载链接无效。")
        if job.org_id != org_id or (job.site_id or "") != (site_id or ""):
            raise ExportForbidden("下载链接不属于该租户，已拒绝。")
        self.storage.verify(key, exp, sig, job.org_id, job.site_id or "")
        return self.storage.get(key), job.file_name or key.rsplit("/", 1)[-1]

    # —— 工具 ——
    def _active_count(self, session: Session, user_id: str) -> int:
        return int(
            session.execute(
                select(func.count())
                .select_from(SopExportJob)
                .where(
                    SopExportJob.user_id == user_id,
                    SopExportJob.status.in_(ACTIVE_STATUSES),
                    SopExportJob.deleted_at.is_(None),
                )
            ).scalar_one()
        )


__all__ = ["ExportService", "STATUS_URL_TEMPLATE"]
