"""测试辅助：批量造数、假 Redis、请求头。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models import SopInstance, SopInstanceStep, SopTemplate
from app.seed import ORG_ID

BULK_TEMPLATE_ID = "tpl-bulk"
BULK_INSTANCE_ID = "inst-bulk"
BULK_CREATED_AT = datetime(2026, 12, 1, 9, 0, 0)


def ensure_bulk_template(session: Session) -> None:
    if session.get(SopTemplate, BULK_TEMPLATE_ID) is None:
        session.add(
            SopTemplate(
                id=BULK_TEMPLATE_ID,
                org_id=ORG_ID,
                code="SOP-T-BULK",
                name="压测用虚构模板",
                current_version="v1",
            )
        )
        session.flush()
    if session.get(SopInstance, BULK_INSTANCE_ID) is None:
        session.add(
            SopInstance(
                id=BULK_INSTANCE_ID,
                org_id=ORG_ID,
                site_id="site-01",
                template_id=BULK_TEMPLATE_ID,
                version_no="v1",
                site_name="云栖会所",
                owner_role="前台主管",
                status="done",
                started_at=BULK_CREATED_AT,
                finished_at=BULK_CREATED_AT,
                duration_minutes=10,
                is_timeout=False,
                created_at=BULK_CREATED_AT,
            )
        )
        session.flush()


def bulk_insert_steps(session: Session, count: int, offset: int = 0) -> int:
    """插入 count 条步骤明细（全部 done、未超时、未跳过），返回插入条数。

    `offset` 让同一测试里多次追加也不会撞主键。
    """

    ensure_bulk_template(session)
    payload = [
        {
            "id": f"bulk-step-{offset + i:06d}",
            "org_id": ORG_ID,
            "site_id": None,
            "instance_id": BULK_INSTANCE_ID,
            "seq": offset + i,
            "name": f"批量步骤{offset + i}",
            "owner_role": "前台主管",
            "status": "done",
            "started_at": BULK_CREATED_AT,
            "finished_at": BULK_CREATED_AT,
            "duration_minutes": 1,
            "is_timeout": False,
            "is_skipped": False,
            "skip_reason": None,
            "timeout_minutes": 0,
            "created_at": BULK_CREATED_AT,
            "created_by": "bulk",
            "updated_at": BULK_CREATED_AT,
            "deleted_at": None,
        }
        for i in range(count)
    ]
    session.execute(insert(SopInstanceStep), payload)
    session.commit()
    return len(payload)


BULK_PAYLOAD = {
    "template_id": BULK_TEMPLATE_ID,
    "from": "2026-12-01T00:00:00",
    "to": "2026-12-31T23:59:59",
    "format": "xlsx",
}


class FakeRedis:
    """够用的 Redis 替身：覆盖队列与并发计数用到的命令。"""

    def __init__(self) -> None:
        self.values: dict[str, int] = {}
        self.lists: dict[str, list] = {}
        self.ttls: dict[str, int] = {}
        self.commands: list[tuple] = []

    # 计数
    def incr(self, key: str) -> int:
        self.commands.append(("incr", key))
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    def decr(self, key: str) -> int:
        self.commands.append(("decr", key))
        self.values[key] = int(self.values.get(key, 0)) - 1
        return self.values[key]

    def get(self, key: str):
        return self.values.get(key)

    def set(self, key: str, value, ex: int | None = None) -> bool:
        self.commands.append(("set", key, value, ex))
        self.values[key] = int(value)
        if ex:
            self.ttls[key] = ex
        return True

    def expire(self, key: str, ttl: int) -> bool:
        self.commands.append(("expire", key, ttl))
        self.ttls[key] = ttl
        return True

    # 列表
    def lpush(self, key: str, value: str) -> int:
        self.commands.append(("lpush", key, value))
        self.lists.setdefault(key, []).insert(0, value)
        return len(self.lists[key])

    def brpop(self, keys, timeout: int = 0):
        self.commands.append(("brpop", tuple(keys), timeout))
        for key in keys:
            if self.lists.get(key):
                return (key, self.lists[key].pop())
        return None

    def llen(self, key: str) -> int:
        return len(self.lists.get(key, []))
