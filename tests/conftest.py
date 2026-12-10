"""pytest 公共夹具：内存 SQLite + 本地对象存储 + 内存队列。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("SOP_EXPORT_SIGNING_SECRET", "unit-test-" + "x" * 32)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import load_settings, settings_with  # noqa: E402
from app.main import create_app  # noqa: E402
from app.seed import ORG_ID, build_fictional_dataset  # noqa: E402

DEFAULT_HEADERS = {
    "X-User-Id": "user-001",
    "X-Org-Id": ORG_ID,
    "X-Roles": "sop_reviewer",
}

DEV_ENV = {
    "SOP_EXPORT_DATABASE_URL": "sqlite+pysqlite:///:memory:",
    "SOP_EXPORT_STORAGE": "local",
    "SOP_EXPORT_QUEUE": "memory",
    "SOP_EXPORT_SIGNING_SECRET": "unit-test-" + "x" * 32,
    "SOP_EXPORT_PUBLIC_BASE_URL": "http://testserver",
    "SOP_EXPORT_LINK_TTL_SECONDS": "86400",
    "SOP_EXPORT_ROW_LIMIT": "50000",
    "SOP_EXPORT_MAX_ACTIVE_JOBS": "2",
}


def make_settings(tmp_path: Path, **overrides):
    env = dict(DEV_ENV)
    env["SOP_EXPORT_LOCAL_DIR"] = str(Path(tmp_path) / "objects")
    settings = load_settings(env)
    if overrides:
        settings = settings_with(settings, **overrides)
    return settings


@pytest.fixture
def settings(tmp_path: Path):
    return make_settings(tmp_path)


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


@pytest.fixture
def session_factory(app):
    return app.state.session_factory


@pytest.fixture
def session(session_factory):
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def seeded(session):
    """写入虚构数据（3 个模板 / 13 个实例 / 58 个步骤）。"""

    build_fictional_dataset(session)
    return session


@pytest.fixture
def service(app):
    return app.state.export_service


@pytest.fixture
def headers() -> dict[str, str]:
    return dict(DEFAULT_HEADERS)


@pytest.fixture
def export_payload() -> dict:
    return {
        "template_id": "tpl-0001",
        "from": "2026-11-01T00:00:00",
        "to": "2026-11-30T23:59:59",
        "format": "xlsx",
    }


def register(client: TestClient, payload: dict, headers: dict) -> dict:
    response = client.post("/api/sop-review/exports", json=payload, headers=headers)
    return response
