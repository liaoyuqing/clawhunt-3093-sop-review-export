"""AC3：同一用户同时最多 2 个进行中任务，第 3 个被拒绝。

实现口径：拒绝返回 **429 TOO_MANY_CONCURRENT_EXPORTS**（带 Retry-After），
因为这是并发/限流语义；422 留给参数与行数上限错误。
"""

from __future__ import annotations

from sqlalchemy import select

from app.models import SopExportJob

PAYLOAD = {
    "template_id": "tpl-0001",
    "from": "2026-11-01T00:00:00",
    "to": "2026-11-30T23:59:59",
    "format": "xlsx",
}


def _post(client, headers, payload=None):
    return client.post("/api/sop-review/exports", json=payload or PAYLOAD, headers=headers)


def test_third_concurrent_export_is_rejected(client, headers, seeded, session):
    first = _post(client, headers)
    second = _post(client, headers)
    third = _post(client, headers)

    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert third.status_code == 429, third.text

    body = third.json()
    assert body["code"] == "TOO_MANY_CONCURRENT_EXPORTS"
    assert "最多 2 个" in body["message"]
    assert body["details"]["limit"] == 2
    assert body["details"]["active"] == 2
    assert third.headers.get("Retry-After")

    jobs = session.execute(select(SopExportJob)).scalars().all()
    assert len(jobs) == 2, "被拒的第 3 次不能落任务"


def test_running_job_also_occupies_a_slot(client, headers, seeded, session, service):
    first = _post(client, headers)
    second = _post(client, headers)
    # 把第 1 个置为 running，确认 queued/running 都算「进行中」
    job = session.get(SopExportJob, first.json()["export_id"])
    job.status = "running"
    session.commit()

    assert session.get(SopExportJob, second.json()["export_id"]).status == "queued"
    assert _post(client, headers).status_code == 429


def test_slot_released_after_done(client, headers, seeded, service):
    first = _post(client, headers)
    second = _post(client, headers)
    assert _post(client, headers).status_code == 429

    service.run(first.json()["export_id"])
    status = client.get(f"/api/sop-review/exports/{first.json()['export_id']}", headers=headers).json()
    assert status["status"] == "done"

    again = _post(client, headers)
    assert again.status_code == 202, again.text


def test_slot_released_after_failed(client, headers, seeded, service, app):
    first = _post(client, headers)
    _post(client, headers)
    assert _post(client, headers).status_code == 429

    def boom(*_args, **_kwargs):
        raise RuntimeError("对象存储不可用（模拟）")

    original = app.state.storage.put
    app.state.storage.put = boom
    try:
        service.run(first.json()["export_id"])
    finally:
        app.state.storage.put = original

    failed = client.get(f"/api/sop-review/exports/{first.json()['export_id']}", headers=headers).json()
    assert failed["status"] == "failed"
    assert "对象存储不可用" in failed["failure_reason"]

    # 失败路径必须释放席位，否则用户被永久锁死
    assert _post(client, headers).status_code == 202


def test_different_users_have_independent_seats(client, seeded):
    alice = {"X-User-Id": "user-alice", "X-Org-Id": "org-fictional-001", "X-Roles": "sop_reviewer"}
    bob = {"X-User-Id": "user-bob", "X-Org-Id": "org-fictional-001", "X-Roles": "sop_reviewer"}

    assert _post(client, alice).status_code == 202
    assert _post(client, alice).status_code == 202
    assert _post(client, alice).status_code == 429

    # Bob 不受 Alice 席位影响
    assert _post(client, bob).status_code == 202
    assert _post(client, bob).status_code == 202
    assert _post(client, bob).status_code == 429


def test_limiter_counter_matches_active_jobs(client, headers, seeded, session, service):
    ids = [_post(client, headers).json()["export_id"] for _ in range(2)]
    active = session.execute(
        select(SopExportJob).where(SopExportJob.status.in_(["queued", "running"]))
    ).scalars().all()
    assert len(active) == 2
    assert service.limiter.count("user-001") == 2

    service.run(ids[0])
    assert service.limiter.count("user-001") == 1
