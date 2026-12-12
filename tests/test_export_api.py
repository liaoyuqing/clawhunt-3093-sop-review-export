"""接口契约：POST /api/sop-review/exports 与 GET /api/sop-review/exports/{id}。"""

from __future__ import annotations

import uuid

from app.seed import ORG_ID

BASE = "/api/sop-review/exports"
PAYLOAD = {
    "template_id": "tpl-0001",
    "from": "2026-11-01T00:00:00",
    "to": "2026-11-30T23:59:59",
    "format": "xlsx",
}


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_create_export_returns_export_id_and_status_url(client, headers, seeded):
    response = client.post(BASE, json=PAYLOAD, headers=headers)
    assert response.status_code == 202, response.text
    body = response.json()
    uuid.UUID(body["export_id"])  # 是合法 UUID
    assert body["status"] == "queued"
    assert body["row_limit"] == 50000
    assert body["estimated_rows"] == 61
    assert body["status_url"] == f"{BASE}/{body['export_id']}"
    assert body["format"] == "xlsx"


def test_template_id_is_required(client, headers, seeded):
    body = {k: v for k, v in PAYLOAD.items() if k != "template_id"}
    response = client.post(BASE, json=body, headers=headers)
    assert response.status_code == 422
    assert "template_id" in response.text


def test_blank_template_id_rejected(client, headers, seeded):
    response = client.post(BASE, json={**PAYLOAD, "template_id": "   "}, headers=headers)
    assert response.status_code == 422


def test_invalid_format_rejected(client, headers, seeded):
    response = client.post(BASE, json={**PAYLOAD, "format": "pdf"}, headers=headers)
    assert response.status_code == 422


def test_unknown_field_rejected(client, headers, seeded):
    response = client.post(BASE, json={**PAYLOAD, "bucket": "whatever"}, headers=headers)
    assert response.status_code == 422


def test_from_after_to_rejected(client, headers, seeded):
    response = client.post(
        BASE,
        json={**PAYLOAD, "from": "2026-12-01T00:00:00", "to": "2026-11-01T00:00:00"},
        headers=headers,
    )
    assert response.status_code == 422


def test_version_no_is_optional_and_filters(client, headers, seeded, service):
    without = client.post(BASE, json=PAYLOAD, headers=headers)
    assert without.status_code == 202
    assert without.json()["version_no"] is None
    assert without.json()["estimated_rows"] == 61

    with_v2 = client.post(BASE, json={**PAYLOAD, "version_no": "v2"}, headers=headers)
    assert with_v2.status_code == 202, with_v2.text
    assert with_v2.json()["version_no"] == "v2"
    # v2：18 条步骤 + 0 条超时 + 1 行跳过分布 + 1 行概览
    assert with_v2.json()["estimated_rows"] == 20

    service.run(with_v2.json()["export_id"])
    status = client.get(f"{BASE}/{with_v2.json()['export_id']}", headers=headers).json()
    assert status["rows"] == 20


def test_both_formats_accepted(client, headers, seeded):
    for fmt in ("xlsx", "csv"):
        response = client.post(BASE, json={**PAYLOAD, "format": fmt}, headers=headers)
        assert response.status_code == 202, response.text
        assert response.json()["format"] == fmt


def test_unknown_export_returns_404(client, headers):
    response = client.get(f"{BASE}/{uuid.uuid4()}", headers=headers)
    assert response.status_code == 404
    assert response.json()["code"] == "EXPORT_NOT_FOUND"


def test_other_users_export_is_forbidden(client, headers, seeded):
    created = client.post(BASE, json=PAYLOAD, headers=headers).json()["export_id"]
    other = {"X-User-Id": "user-002", "X-Org-Id": ORG_ID, "X-Roles": "sop_reviewer"}
    response = client.get(f"{BASE}/{created}", headers=other)
    assert response.status_code == 403
    assert response.json()["code"] == "EXPORT_FORBIDDEN"


def test_admin_can_read_others_export(client, headers, seeded):
    created = client.post(BASE, json=PAYLOAD, headers=headers).json()["export_id"]
    admin = {"X-User-Id": "user-admin", "X-Org-Id": ORG_ID, "X-Roles": "org_admin"}
    assert client.get(f"{BASE}/{created}", headers=admin).status_code == 200


def test_other_org_cannot_see_export(client, headers, seeded):
    created = client.post(BASE, json=PAYLOAD, headers=headers).json()["export_id"]
    other_org = {"X-User-Id": "user-001", "X-Org-Id": "org-other", "X-Roles": "org_admin"}
    assert client.get(f"{BASE}/{created}", headers=other_org).status_code == 404


def test_permission_required(client, seeded):
    viewer = {"X-User-Id": "user-viewer", "X-Org-Id": ORG_ID, "X-Roles": "viewer"}
    response = client.post(BASE, json=PAYLOAD, headers=viewer)
    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"


def test_permission_point_grants_access(client, seeded):
    granted = {
        "X-User-Id": "user-viewer",
        "X-Org-Id": ORG_ID,
        "X-Roles": "viewer",
        "X-Permissions": "sop_review:export",
    }
    assert client.post(BASE, json=PAYLOAD, headers=granted).status_code == 202


def test_missing_identity_is_401(client, seeded):
    assert client.post(BASE, json=PAYLOAD).status_code == 401


def test_site_scope_narrows_data(client, seeded):
    """S2-IAM 数据范围：只给 site-03 时，行数应显著少于全量。"""

    all_rows = client.post(
        BASE,
        json=PAYLOAD,
        headers={"X-User-Id": "u1", "X-Org-Id": ORG_ID, "X-Roles": "sop_reviewer"},
    ).json()["estimated_rows"]
    scoped = client.post(
        BASE,
        json=PAYLOAD,
        headers={
            "X-User-Id": "u2",
            "X-Org-Id": ORG_ID,
            "X-Roles": "site_manager",
            "X-Site-Scope": "site-03",
        },
    ).json()["estimated_rows"]
    assert scoped < all_rows
    assert scoped > 0
