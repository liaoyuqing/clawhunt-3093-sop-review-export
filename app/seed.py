"""虚构测试数据（**全部为编造**，不含任何真实个人信息/企业信息）。

一份数据两处用：
- `scripts/generate_sample.py` 用它生成仓库里的样例 xlsx / csv.zip；
- 测试用它建 SQLite 库，断言导出结果与这里的计划一致。

关键设计：`sop_instances` 上刻意写了手机号、证件号两列 —— 导出的列白名单里
没有它们，AC4 因此可以「有东西可泄漏但确实没泄漏」地被断言。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterator

from sqlalchemy.orm import Session

from app.models import SopInstance, SopInstanceStep, SopTemplate, utcnow

ORG_ID = "org-fictional-001"
DEMO_TEMPLATE_CODE = "SOP-T-001"

FICTIONAL_TEMPLATES: tuple[dict, ...] = (
    {"id": "tpl-0001", "code": "SOP-T-001", "name": "会员接待标准流程", "version": "v1"},
    {"id": "tpl-0002", "code": "SOP-T-002", "name": "会所活动执行流程", "version": "v2"},
    {"id": "tpl-0003", "code": "SOP-T-003", "name": "会员投诉处理流程", "version": "v1"},
)

STEP_LIBRARY: dict[str, tuple[str, ...]] = {
    "SOP-T-001": ("预约确认", "到访登记", "需求访谈", "方案讲解", "签约续费", "离场回访"),
    "SOP-T-002": ("活动立项", "物料准备", "场地布置", "活动执行", "复盘归档"),
    "SOP-T-003": ("投诉受理", "责任判定", "处置方案", "回访确认", "结案归档"),
}

BASE_DAY = datetime(2026, 11, 1, 9, 0, 0)


@dataclass(frozen=True)
class InstancePlan:
    tpl: str
    version: str
    site_id: str
    site: str
    role: str
    status: str
    duration: int
    day: int


#: 13 个实例：SOP-T-001 的 v1（6 个，含 2 个超时）与 v2（3 个），另两个模板各若干
INSTANCE_PLAN: tuple[InstancePlan, ...] = (
    InstancePlan("SOP-T-001", "v1", "site-01", "云栖会所", "前台主管", "done", 42, 0),
    InstancePlan("SOP-T-001", "v1", "site-02", "滨江会所", "会所经理", "done", 55, 1),
    InstancePlan("SOP-T-001", "v1", "site-03", "南山会所", "前台主管", "done", 38, 3),
    InstancePlan("SOP-T-001", "v1", "site-04", "湖畔会所", "运营专员", "running", 0, 5),
    InstancePlan("SOP-T-001", "v1", "site-01", "云栖会所", "会所经理", "done", 61, 7),
    InstancePlan("SOP-T-001", "v1", "site-02", "滨江会所", "前台主管", "running", 0, 9),
    InstancePlan("SOP-T-001", "v2", "site-03", "南山会所", "前台主管", "done", 28, 12),
    InstancePlan("SOP-T-001", "v2", "site-04", "湖畔会所", "运营专员", "done", 35, 14),
    InstancePlan("SOP-T-001", "v2", "site-01", "云栖会所", "会所经理", "done", 31, 16),
    InstancePlan("SOP-T-002", "v2", "site-02", "滨江会所", "活动策划", "done", 74, 2),
    InstancePlan("SOP-T-002", "v2", "site-03", "南山会所", "活动策划", "done", 66, 8),
    InstancePlan("SOP-T-003", "v1", "site-04", "湖畔会所", "客服专员", "done", 33, 4),
    InstancePlan("SOP-T-003", "v1", "site-01", "云栖会所", "客服专员", "done", 41, 11),
)

#: 超时步骤：(实例下标, 步骤序号) -> 超时分钟数；合计 90 分钟
TIMEOUT_STEPS: dict[tuple[int, int], int] = {(1, 4): 30, (4, 2): 45, (4, 5): 15}

#: 跳过步骤：(实例下标, 步骤序号) -> 跳过原因
SKIP_STEPS: dict[tuple[int, int], str] = {
    (0, 5): "客户未到场",
    (2, 5): "客户未到场",
    (4, 3): "环节已合并",
    (7, 2): "环节已合并",
}

#: 虚构 PII：格式合法但内容编造，仅存在于源表，绝不会进入导出
FICTIONAL_PHONES = tuple(f"1380000{i:04d}" for i in range(1, 20))
FICTIONAL_ID_CARDS = tuple(f"11010119900101{i:04d}" for i in range(1, 20))


def instance_id(index: int) -> str:
    return f"inst-{index + 1:04d}"


def _step_duration(instance_index: int, seq: int, status: str) -> int:
    if status in {"skipped", "running"}:
        return 0
    return 5 + ((instance_index * 7 + seq * 3) % 13)


def iter_instances() -> Iterator[dict]:
    for index, plan in enumerate(INSTANCE_PLAN):
        created = BASE_DAY + timedelta(days=plan.day)
        timeout_flag = any(key[0] == index for key in TIMEOUT_STEPS)
        yield {
            "index": index,
            "id": instance_id(index),
            "template_code": plan.tpl,
            "version_no": plan.version,
            "site_id": plan.site_id,
            "site_name": plan.site,
            "owner_role": plan.role,
            "status": plan.status,
            "duration_minutes": plan.duration,
            "is_timeout": timeout_flag,
            "started_at": created,
            "finished_at": created + timedelta(minutes=plan.duration) if plan.status == "done" else None,
            "created_at": created,
            "member_phone": FICTIONAL_PHONES[index % len(FICTIONAL_PHONES)],
            "member_id_card": FICTIONAL_ID_CARDS[index % len(FICTIONAL_ID_CARDS)],
        }


def iter_steps(template_code: str | None = None) -> Iterator[dict]:
    steps_by_tpl = STEP_LIBRARY
    for index, plan in enumerate(INSTANCE_PLAN):
        if template_code and plan.tpl != template_code:
            continue
        names = steps_by_tpl[plan.tpl]
        for seq, name in enumerate(names, start=1):
            timeout_minutes = TIMEOUT_STEPS.get((index, seq), 0)
            skip_reason = SKIP_STEPS.get((index, seq))
            if skip_reason:
                status = "skipped"
            elif timeout_minutes:
                status = "timeout"
            elif plan.status == "running" and seq > 2:
                status = "running"
            else:
                status = "done"
            duration = _step_duration(index, seq, status)
            started = BASE_DAY + timedelta(days=plan.day, minutes=seq * 20)
            yield {
                "index": index,
                "id": f"step-{index + 1:04d}-{seq}",
                "instance_id": instance_id(index),
                "template_code": plan.tpl,
                "seq": seq,
                "name": name,
                "owner_role": plan.role,
                "status": status,
                "started_at": started,
                "finished_at": started + timedelta(minutes=duration) if duration else None,
                "duration_minutes": duration,
                "is_timeout": bool(timeout_minutes),
                "is_skipped": bool(skip_reason),
                "skip_reason": skip_reason,
                "timeout_minutes": timeout_minutes,
            }


def build_fictional_dataset(session: Session, *, commit: bool = True) -> dict:
    """把虚构数据写入数据库，返回统计摘要（测试与样例生成共用）。"""

    now = utcnow()
    templates = {t["code"]: t for t in FICTIONAL_TEMPLATES}
    for tpl in FICTIONAL_TEMPLATES:
        session.add(
            SopTemplate(
                id=tpl["id"],
                org_id=ORG_ID,
                site_id=None,
                code=tpl["code"],
                name=tpl["name"],
                current_version=tpl["version"],
                created_at=now,
                updated_at=now,
                created_by="seed",
            )
        )
    # 模板必须先落库：SQLite 打开了 foreign_keys，且模型没有声明 relationship，
    # SQLAlchemy 不会自动按 FK 排序，因此这里显式分段 flush。
    session.flush()

    for item in iter_instances():
        tpl = templates[item["template_code"]]
        session.add(
            SopInstance(
                id=item["id"],
                org_id=ORG_ID,
                site_id=item["site_id"],
                template_id=tpl["id"],
                version_no=item["version_no"],
                site_name=item["site_name"],
                owner_role=item["owner_role"],
                status=item["status"],
                started_at=item["started_at"],
                finished_at=item["finished_at"],
                duration_minutes=item["duration_minutes"],
                is_timeout=item["is_timeout"],
                member_phone=item["member_phone"],
                member_id_card=item["member_id_card"],
                created_at=item["created_at"],
                updated_at=now,
                created_by="seed",
            )
        )
    session.flush()

    for item in iter_steps():
        session.add(
            SopInstanceStep(
                id=item["id"],
                org_id=ORG_ID,
                site_id=None,
                instance_id=item["instance_id"],
                seq=item["seq"],
                name=item["name"],
                owner_role=item["owner_role"],
                status=item["status"],
                started_at=item["started_at"],
                finished_at=item["finished_at"],
                duration_minutes=item["duration_minutes"],
                is_timeout=item["is_timeout"],
                is_skipped=item["is_skipped"],
                skip_reason=item["skip_reason"],
                timeout_minutes=item["timeout_minutes"],
                created_at=item["started_at"],
                updated_at=now,
                created_by="seed",
            )
        )

    if commit:
        session.commit()
    return sample_expectation()


def sample_expectation() -> dict:
    """样例（SOP-T-001，2026-11 全月）应当得到的精确统计 —— 单一事实来源。"""

    instances = [i for i in iter_instances() if i["template_code"] == DEMO_TEMPLATE_CODE]
    steps = list(iter_steps(DEMO_TEMPLATE_CODE))
    versions = sorted({i["version_no"] for i in instances})
    skip_reasons = sorted({s["skip_reason"] for s in steps if s["is_skipped"]})
    return {
        "overview_rows": len(versions),
        "step_rows": len(steps),
        "skip_rows": len(skip_reasons),
        "timeout_rows": sum(1 for s in steps if s["is_timeout"]),
        "timeout_minutes_total": sum(s["timeout_minutes"] for s in steps if s["is_timeout"]),
        "step_duration_sum": sum(s["duration_minutes"] for s in steps),
        "instance_total": len(instances),
        "instances_done": sum(1 for i in instances if i["status"] == "done"),
        "instances_timeout": sum(1 for i in instances if i["is_timeout"]),
        "skipped_steps": sum(1 for s in steps if s["is_skipped"]),
        "total_rows": len(versions) + len(steps) + len(skip_reasons) + sum(
            1 for s in steps if s["is_timeout"]
        ),
    }


SAMPLE_DATE_FROM = datetime(2026, 11, 1, 0, 0, 0)
SAMPLE_DATE_TO = datetime(2026, 11, 30, 23, 59, 59)


__all__ = [
    "DEMO_TEMPLATE_CODE",
    "FICTIONAL_ID_CARDS",
    "FICTIONAL_PHONES",
    "ORG_ID",
    "SAMPLE_DATE_FROM",
    "SAMPLE_DATE_TO",
    "build_fictional_dataset",
    "iter_instances",
    "iter_steps",
    "sample_expectation",
]
