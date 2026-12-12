"""状态机 queued -> running -> done|failed，以及 24 小时下载链接。

`download_expires_at` 在任务完成时固定为 `finished_at + 86400s`，重复查询状态
不会续期；过期后状态接口不再给链接，旧链接直接 410。
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlparse

import pytest
from openpyxl import load_workbook

from app.models import SopExportJob, utcnow
from app.seed import ORG_ID
from tests.support import BULK_PAYLOAD, bulk_insert_steps

BASE = "/api/sop-review/exports"


def _submit(client, headers, fmt: str = "xlsx", template_id: str = "tpl-0001"):
    payload = {
        "template_id": template_id,
        "from": "2026-11-01T00:00:00",
        "to": "2026-11-30T23:59:59",
        "format": fmt,
    }
    response = client.post(BASE, json=payload, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()["export_id"]


def _get(client, headers, export_id):
    return client.get(f"{BASE}/{export_id}", headers=headers).json()


def _download(client, url: str):
    parsed = urlparse(url)
    return client.get(parsed.path + ("?" + parsed.query if parsed.query else ""))


def test_queued_export_has_no_download_link(client, headers, seeded):
    export_id = _submit(client, headers)
    body = _get(client, headers, export_id)
    assert body["status"] == "queued"
    assert body["download_url"] is None
    assert body["download_expires_at"] is None
    assert body["rows"] == 0


def test_done_export_serves_xlsx_with_24h_link(client, headers, seeded, service, session):
    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)

    assert body["status"] == "done"
    assert body["rows"] == 61
    assert body["started_at"] and body["finished_at"]

    job = session.get(SopExportJob, export_id)
    assert job.download_expires_at - job.finished_at == timedelta(seconds=86400)
    assert job.object_key == f"exports/{export_id}/sop-review-{export_id}.xlsx"
    assert 0 < body["download_expires_in_seconds"] <= 86400

    response = _download(client, body["download_url"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert len(response.content) == body["file_size_bytes"] > 0

    wb = load_workbook(io.BytesIO(response.content))
    assert wb.sheetnames == ["概览", "步骤明细", "跳过原因分布", "超时实例清单"]


def test_done_export_serves_zip_for_csv(client, headers, seeded, service):
    export_id = _submit(client, headers, fmt="csv")
    service.run(export_id)
    body = _get(client, headers, export_id)
    assert body["status"] == "done"
    assert body["file_name"].endswith(".zip")

    response = _download(client, body["download_url"])
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == [
            "概览.csv",
            "步骤明细.csv",
            "跳过原因分布.csv",
            "超时实例清单.csv",
        ]


def test_link_does_not_get_extended_by_repeated_status_calls(client, headers, seeded, service):
    export_id = _submit(client, headers)
    service.run(export_id)
    first = _get(client, headers, export_id)
    second = _get(client, headers, export_id)

    first_exp = parse_qs(urlparse(first["download_url"]).query)["exp"][0]
    second_exp = parse_qs(urlparse(second["download_url"]).query)["exp"][0]
    assert first_exp == second_exp  # URL 的到期时刻固定，不随查询时间漂移

    expires_at = datetime.fromtimestamp(int(first_exp), tz=timezone.utc).replace(tzinfo=None)
    assert datetime.fromisoformat(first["download_expires_at"]) == expires_at
    assert datetime.fromisoformat(second["download_expires_at"]) == expires_at
    assert 0 < second["download_expires_in_seconds"] <= 86400
    assert second["download_expires_in_seconds"] <= first["download_expires_in_seconds"]


def test_expired_link_returns_410_and_status_flags_expiry(
    client, headers, seeded, service, session, app
):
    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)
    old_url = body["download_url"]
    assert body["download_expires_in_seconds"] <= 86_400

    job = session.get(SopExportJob, export_id)

    # 已签发的 URL 自带 exp（完成时刻 +24h），改 DB 不会提前吊销它：这是期望行为，
    # 链接的过期由签名里的 exp 决定，状态接口不再续期。
    assert _download(client, old_url).status_code == 200

    # 伪造一个签名正确但 exp 已过的令牌，验证端点自己的过期判定（410）。
    storage = app.state.storage
    past = int((utcnow() - timedelta(minutes=1)).replace(tzinfo=timezone.utc).timestamp())
    sig = storage.sign(job.object_key, past, job.org_id, job.site_id or "")
    expired = client.get(
        f"{BASE}/download",
        params={
            "key": job.object_key,
            "exp": past,
            "org_id": job.org_id,
            "site_id": job.site_id or "",
            "sig": sig,
        },
    )
    assert expired.status_code == 410
    assert expired.json()["code"] == "DOWNLOAD_LINK_EXPIRED"

    # DB 标记过期后，状态接口不再给新链接
    job.download_expires_at = utcnow() - timedelta(minutes=1)
    session.commit()
    after = _get(client, headers, export_id)
    assert after["status"] == "done"
    assert after["download_url"] is None
    assert after["download_expired"] is True


def test_tampered_signature_is_rejected(client, headers, seeded, service):
    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)
    tampered = body["download_url"][:-8] + "deadbeef"
    response = _download(client, tampered)
    assert response.status_code == 403
    assert response.json()["code"] == "DOWNLOAD_LINK_INVALID"


def test_download_security_headers(client, headers, seeded, service):
    """下载响应必须带防嗅探 / 防渲染 / 不缓存头，文件名按附件处理。"""

    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)
    response = _download(client, body["download_url"])
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert response.headers["cache-control"] == "private, no-store"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="')
    assert "filename*=UTF-8''" in disposition


def test_content_disposition_sanitizes_and_encodes_filename(
    client, headers, seeded, service, session
):
    """file_name 可含中文/引号/CRLF：回退只留 ascii，filename* 做 percent 编码。"""

    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)
    job = session.get(SopExportJob, export_id)
    evil = '复盘"报告\r\n.xlsx'
    job.file_name = evil
    session.commit()

    response = _download(client, body["download_url"])
    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert f"filename*=UTF-8''{quote(evil, safe='')}" in disposition
    fallback = disposition.split('filename="', 1)[1].split('"', 1)[0]
    assert re.fullmatch(r"[A-Za-z0-9._-]+", fallback)


def test_download_token_is_bound_to_org(client, headers, seeded, service, session, app):
    """签名正确但租户不匹配：服务层先查归属，仍 403。"""

    export_id = _submit(client, headers)
    service.run(export_id)
    job = session.get(SopExportJob, export_id)
    expires = int((utcnow() + timedelta(minutes=5)).replace(tzinfo=timezone.utc).timestamp())
    forged = app.state.storage.sign(job.object_key, expires, "other-org", job.site_id or "")
    response = client.get(
        f"{BASE}/download",
        params={
            "key": job.object_key,
            "exp": expires,
            "org_id": "other-org",
            "site_id": job.site_id or "",
            "sig": forged,
        },
    )
    assert response.status_code == 403
    assert response.json()["code"] == "EXPORT_FORBIDDEN"


def test_download_requires_tenant_params(client, headers, seeded, service):
    export_id = _submit(client, headers)
    service.run(export_id)
    body = _get(client, headers, export_id)
    parsed = urlparse(body["download_url"])
    query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    query.pop("org_id")
    response = client.get(parsed.path, params=query)
    assert response.status_code == 422


def test_failed_export_reports_reason_without_link(client, headers, seeded, service, app):
    export_id = _submit(client, headers)

    def boom(*_args, **_kwargs):
        raise RuntimeError("对象存储不可用（模拟）")

    original = app.state.storage.put
    app.state.storage.put = boom
    try:
        service.run(export_id)
    finally:
        app.state.storage.put = original

    body = _get(client, headers, export_id)
    assert body["status"] == "failed"
    assert body["failure_code"] == "EXPORT_FAILED"
    assert "对象存储不可用" in body["failure_reason"]
    assert body["download_url"] is None


def test_run_time_limit_guard_marks_failed_and_stores_nothing(
    client, headers, seeded, service, session, settings
):
    """提交后数据增长：执行期兜底判限，置 failed 且不落对象存储。"""

    export_id = client.post(BASE, json=BULK_PAYLOAD, headers=headers).json()["export_id"]
    bulk_insert_steps(seeded, 49_000)
    bulk_insert_steps(seeded, 2_000, offset=49_000)  # 提交后新增 -> 总数 51001 超限

    service.run(export_id)

    body = _get(client, headers, export_id)
    assert body["status"] == "failed"
    assert body["failure_code"] == "EXPORT_TOO_LARGE_AT_RUN"
    assert "缩小时间范围" in body["failure_reason"]
    assert body["download_url"] is None

    job = session.get(SopExportJob, export_id)
    assert job.object_key is None
    assert not (settings.local_dir / "exports" / export_id).exists()


def test_rerun_is_idempotent(client, headers, seeded, service, session):
    export_id = _submit(client, headers)
    service.run(export_id)
    first = session.get(SopExportJob, export_id)
    first_size = first.file_size_bytes
    first_finished = first.finished_at

    service.run(export_id)  # 重复执行应被状态机挡住
    session.expire_all()
    again = session.get(SopExportJob, export_id)
    assert again.status == "done"
    assert again.file_size_bytes == first_size
    assert again.finished_at == first_finished


def test_download_rejects_unknown_key(client, headers):
    response = client.get(BASE + "/download?key=exports/none/x.xlsx&exp=1&org_id=org-x&sig=abc")
    assert response.status_code in (403, 410)
