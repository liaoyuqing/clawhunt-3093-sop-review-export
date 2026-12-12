"""取数：把 S3-SOP 侧的执行数据聚合成四张表。

行数口径（README 同步说明）：一次导出的「行数」= 四张表的数据行数之和
（概览 + 步骤明细 + 跳过原因分布 + 超时实例清单，不含表头）。这样 50000 行上限
约束的是最终交付物的真实体积，而不是单表行数。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Integer, case, func, select
from sqlalchemy.orm import Session

from app.export.columns import (
    SHEET_OVERVIEW,
    SHEET_SKIP,
    SHEET_STEPS,
    SHEET_TIMEOUT,
)
from app.models import SopInstance, SopInstanceStep, SopTemplate

UNKNOWN_REASON = "未填写"


@dataclass(frozen=True)
class ExportQuery:
    """一次导出的取数条件（org_id + 数据范围来自 S2-IAM）。"""

    org_id: str
    template_id: str
    version_no: str | None
    date_from: datetime
    date_to: datetime
    site_ids: tuple[str, ...] | None = None


def _instance_conditions(query: ExportQuery) -> list:
    conditions = [
        SopInstance.org_id == query.org_id,
        SopInstance.deleted_at.is_(None),
        SopInstance.template_id == query.template_id,
        SopInstance.created_at >= query.date_from,
        SopInstance.created_at <= query.date_to,
    ]
    if query.version_no:
        conditions.append(SopInstance.version_no == query.version_no)
    if query.site_ids:
        conditions.append(SopInstance.site_id.in_(list(query.site_ids)))
    return conditions


def _step_select(query: ExportQuery):
    return (
        select(
            SopInstanceStep.id.label("step_id"),
            SopInstanceStep.instance_id.label("instance_id"),
            SopInstanceStep.seq.label("seq"),
            SopInstanceStep.name.label("step_name"),
            SopInstanceStep.owner_role.label("step_owner_role"),
            SopInstanceStep.status.label("status"),
            SopInstanceStep.started_at.label("started_at"),
            SopInstanceStep.finished_at.label("finished_at"),
            SopInstanceStep.duration_minutes.label("duration_minutes"),
            SopInstanceStep.is_timeout.label("is_timeout"),
            SopInstanceStep.is_skipped.label("is_skipped"),
            SopInstanceStep.skip_reason.label("skip_reason"),
            SopInstanceStep.timeout_minutes.label("timeout_minutes"),
            SopInstance.version_no.label("version_no"),
            SopInstance.site_name.label("site_name"),
            SopInstance.owner_role.label("instance_owner_role"),
            SopInstance.status.label("instance_status"),
        )
        .select_from(SopInstanceStep)
        .join(SopInstance, SopInstanceStep.instance_id == SopInstance.id)
        .where(*_instance_conditions(query), SopInstanceStep.deleted_at.is_(None))
    )


def count_rows(session: Session, query: ExportQuery) -> int:
    """估算行数（提交时判定 50000 上限用，只有 COUNT，不物化数据）。"""

    steps = session.execute(
        select(func.count()).select_from(_step_select(query).subquery())
    ).scalar_one()

    timeouts = session.execute(
        select(func.count()).select_from(_step_select(query).where(SopInstanceStep.is_timeout.is_(True)).subquery())
    ).scalar_one()

    # 同一个表达式对象同时用于 SELECT 与 GROUP BY：SQLAlchemy 才会复用同一个绑定
    # 参数。若两处各写一次 coalesce()，PostgreSQL 会得到两个不同的占位符
    # （$1 / $2），报 "column ... must appear in the GROUP BY clause"（SQLite 不校验）。
    reason = func.coalesce(SopInstanceStep.skip_reason, UNKNOWN_REASON)
    skip_groups = session.execute(
        select(func.count()).select_from(
            _step_select(query)
            .where(SopInstanceStep.is_skipped.is_(True))
            .with_only_columns(reason.label("reason"))
            .group_by(reason)
            .subquery()
        )
    ).scalar_one()

    overview_groups = session.execute(
        select(func.count(func.distinct(SopInstance.version_no))).where(*_instance_conditions(query))
    ).scalar_one()

    return int(steps) + int(timeouts) + int(skip_groups) + int(overview_groups)


def _template(session: Session, template_id: str) -> tuple[str, str]:
    row = session.execute(
        select(SopTemplate.code, SopTemplate.name).where(
            SopTemplate.id == template_id, SopTemplate.deleted_at.is_(None)
        )
    ).first()
    if row is None:
        return ("", "")
    return (row[0], row[1])


def build_overview(session: Session, query: ExportQuery) -> list[dict]:
    code, name = _template(session, query.template_id)
    conditions = _instance_conditions(query)

    agg = session.execute(
        select(
            SopInstance.version_no.label("version_no"),
            func.count().label("instance_total"),
            func.sum(case((SopInstance.status == "done", 1), else_=0)).label("instance_done"),
            func.sum(case((SopInstance.is_timeout.is_(True), 1), else_=0)).label("instance_timeout"),
            func.avg(SopInstance.duration_minutes).label("avg_duration"),
        )
        .where(*conditions)
        .group_by(SopInstance.version_no)
        .order_by(SopInstance.version_no)
    ).all()

    skipped = dict(
        session.execute(
            select(SopInstance.version_no, func.count())
            .select_from(SopInstanceStep)
            .join(SopInstance, SopInstanceStep.instance_id == SopInstance.id)
            .where(*conditions, SopInstanceStep.deleted_at.is_(None), SopInstanceStep.is_skipped.is_(True))
            .group_by(SopInstance.version_no)
        ).all()
    )

    rows: list[dict] = []
    for row in agg:
        total = int(row.instance_total or 0)
        timed_out = int(row.instance_timeout or 0)
        rows.append(
            {
                "template_code": code,
                "template_name": name,
                "version_no": row.version_no,
                "instance_total": total,
                "instance_done": int(row.instance_done or 0),
                "instance_timeout": timed_out,
                "step_skipped": int(skipped.get(row.version_no, 0)),
                "avg_duration_minutes": round(float(row.avg_duration or 0.0), 2),
                "timeout_rate_pct": round(timed_out / total * 100, 2) if total else 0.0,
            }
        )
    return rows


def build_steps(session: Session, query: ExportQuery) -> list[dict]:
    code, name = _template(session, query.template_id)
    sql = _step_select(query).order_by(
        SopInstance.created_at.asc(), SopInstanceStep.instance_id.asc(), SopInstanceStep.seq.asc()
    )
    rows: list[dict] = []
    for row in session.execute(sql).all():
        rows.append(
            {
                "instance_id": row.instance_id,
                "template_code": code,
                "template_name": name,
                "seq": int(row.seq),
                "step_name": row.step_name,
                "owner_role": row.step_owner_role,
                "status": row.status,
                "started_at": row.started_at,
                "finished_at": row.finished_at,
                "duration_minutes": int(row.duration_minutes or 0),
                "is_timeout": bool(row.is_timeout),
                "is_skipped": bool(row.is_skipped),
            }
        )
    return rows


def build_skip_distribution(session: Session, query: ExportQuery) -> list[dict]:
    reason = func.coalesce(SopInstanceStep.skip_reason, UNKNOWN_REASON)
    sql = (
        _step_select(query)
        .where(SopInstanceStep.is_skipped.is_(True))
        .with_only_columns(
            reason.label("reason"),
            func.count().label("occurrences"),
            func.count(func.distinct(SopInstanceStep.instance_id)).label("instance_count"),
        )
        .group_by(reason)
        .order_by(func.count().desc(), reason.asc())
    )
    raw = session.execute(sql).all()
    total = sum(int(r.occurrences) for r in raw) or 1
    return [
        {
            "skip_reason": r.reason,
            "occurrences": int(r.occurrences),
            "share_pct": round(int(r.occurrences) / total * 100, 2),
            "instance_count": int(r.instance_count),
        }
        for r in raw
    ]


def build_timeouts(session: Session, query: ExportQuery) -> list[dict]:
    sql = (
        _step_select(query)
        .where(SopInstanceStep.is_timeout.is_(True))
        .with_only_columns(
            SopInstanceStep.instance_id.label("instance_id"),
            SopInstance.site_name.label("site_name"),
            SopInstanceStep.owner_role.label("owner_role"),
            SopInstanceStep.name.label("step_name"),
            SopInstanceStep.timeout_minutes.label("timeout_minutes"),
        )
        .order_by(SopInstanceStep.timeout_minutes.desc(), SopInstanceStep.instance_id.asc())
    )
    return [
        {
            "instance_id": r.instance_id,
            "site_name": r.site_name,
            "owner_role": r.owner_role,
            "step_name": r.step_name,
            "timeout_minutes": int(r.timeout_minutes or 0),
        }
        for r in session.execute(sql).all()
    ]


def build_dataset(session: Session, query: ExportQuery) -> dict[str, list[dict]]:
    """四张表的完整数据；顺序与 :data:`app.export.columns.SHEET_ORDER` 一致。"""

    return {
        SHEET_OVERVIEW: build_overview(session, query),
        SHEET_STEPS: build_steps(session, query),
        SHEET_SKIP: build_skip_distribution(session, query),
        SHEET_TIMEOUT: build_timeouts(session, query),
    }


def total_rows(dataset: dict[str, list[dict]]) -> int:
    return sum(len(rows) for rows in dataset.values())


__all__ = [
    "ExportQuery",
    "build_dataset",
    "build_overview",
    "build_skip_distribution",
    "build_steps",
    "build_timeouts",
    "count_rows",
    "total_rows",
]
