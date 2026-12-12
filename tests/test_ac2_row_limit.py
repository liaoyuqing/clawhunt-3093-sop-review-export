"""AC2：单次导出超过 50000 行时接口返回 422，并提示缩小时间范围。

口径：行数 = 四张表数据行数之和（概览 + 步骤明细 + 跳过原因分布 + 超时实例清单）。
判定发生在**提交时**（COUNT 估算），422 不建任务、不占并发席位。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.export.queries import ExportQuery, count_rows
from app.models import SopExportJob
from app.seed import ORG_ID
from tests.support import BULK_PAYLOAD, BULK_TEMPLATE_ID, bulk_insert_steps

ROW_LIMIT = 50_000


def _estimate(session, template_id: str = BULK_TEMPLATE_ID) -> int:
    return count_rows(
        session,
        ExportQuery(
            org_id=ORG_ID,
            template_id=template_id,
            version_no=None,
            date_from=datetime(2026, 12, 1),
            date_to=datetime(2026, 12, 31, 23, 59, 59),
        ),
    )


def test_exactly_row_limit_is_allowed(client, headers, seeded, session):
    # 49999 条步骤 + 1 行概览 = 50000，正好等于上限 -> 允许
    bulk_insert_steps(seeded, ROW_LIMIT - 1)
    assert _estimate(session) == ROW_LIMIT

    response = client.post("/api/sop-review/exports", json=BULK_PAYLOAD, headers=headers)
    assert response.status_code == 202, response.text
    assert response.json()["estimated_rows"] == ROW_LIMIT


def test_over_row_limit_returns_422(client, headers, seeded, session):
    bulk_insert_steps(seeded, ROW_LIMIT)
    assert _estimate(session) == ROW_LIMIT + 1

    response = client.post("/api/sop-review/exports", json=BULK_PAYLOAD, headers=headers)

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "EXPORT_TOO_LARGE"
    assert "缩小时间范围" in body["message"]
    assert body["details"]["estimated_rows"] == ROW_LIMIT + 1
    assert body["details"]["row_limit"] == ROW_LIMIT


def test_rejected_submission_creates_no_job_and_frees_seat(client, headers, seeded, session):
    bulk_insert_steps(seeded, ROW_LIMIT)
    rejected = client.post("/api/sop-review/exports", json=BULK_PAYLOAD, headers=headers)
    assert rejected.status_code == 422
    assert session.execute(select(SopExportJob)).scalars().all() == []

    # 席位未被占用：换一个小范围仍能提交
    ok = client.post(
        "/api/sop-review/exports",
        json={
            "template_id": "tpl-0001",
            "from": "2026-11-01T00:00:00",
            "to": "2026-11-30T23:59:59",
            "format": "xlsx",
        },
        headers=headers,
    )
    assert ok.status_code == 202, ok.text


def test_estimate_equals_exported_rows(client, headers, seeded, service):
    response = client.post(
        "/api/sop-review/exports",
        json={
            "template_id": "tpl-0001",
            "from": "2026-11-01T00:00:00",
            "to": "2026-11-30T23:59:59",
            "format": "xlsx",
        },
        headers=headers,
    )
    assert response.status_code == 202
    export_id = response.json()["export_id"]
    estimated = response.json()["estimated_rows"]
    assert estimated == 61

    service.run(export_id)
    status = client.get(f"/api/sop-review/exports/{export_id}", headers=headers).json()
    assert status["status"] == "done"
    assert status["rows"] == estimated, "预估行数与实际导出行数必须一致，否则上限形同虚设"
