"""对象存储、队列、并发席位三件基础设施的单测（无外部依赖）。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from app.config import ConfigError, Settings, load_settings
from app.errors import DownloadLinkExpired, DownloadLinkInvalid
from app.export.limiter import MemoryLimiter, RedisLimiter
from app.export.queue import RedisQueue
from app.export.storage import LocalStorage, S3Storage
from tests.support import FakeRedis

ROOT = Path(__file__).resolve().parents[1]


# —— 对象存储：配置只来自环境变量 ——
def test_settings_have_no_hardcoded_bucket_or_credentials():
    settings = Settings()
    assert settings.bucket == ""
    assert settings.s3_access_key == ""
    assert settings.s3_secret_key == ""
    assert settings.s3_endpoint == ""


def test_s3_backend_requires_env_configuration():
    with pytest.raises(ConfigError) as exc:
        Settings(storage_backend="s3", bucket="", s3_endpoint="https://storage.example.com")
    assert "SOP_EXPORT_BUCKET" in str(exc.value)


def test_s3_settings_read_from_env_only():
    env = {
        "SOP_EXPORT_STORAGE": "s3",
        "SOP_EXPORT_BUCKET": "<bucket>",
        "SOP_EXPORT_S3_ENDPOINT": "https://storage.example.com",
        "SOP_EXPORT_S3_ACCESS_KEY": "<credentials>",
        "SOP_EXPORT_S3_SECRET_KEY": "<credentials>",
        "SOP_EXPORT_S3_REGION": "cn-north-1",
        "SOP_EXPORT_QUEUE": "redis",
        "SOP_EXPORT_REDIS_URL": "redis://cache:6379/1",
        "SOP_EXPORT_SIGNING_SECRET": "env-test-" + "y" * 32,
    }
    settings = load_settings(env)
    assert settings.bucket == "<bucket>"
    assert settings.queue_key == "sop:export:queue"
    assert settings.redis_url == "redis://cache:6379/1"


def test_s3_presigned_url_expires_in_24_hours():
    storage = S3Storage(
        endpoint="https://storage.example.com",
        bucket="<bucket>",
        access_key="<access-key>",
        secret_key="<secret-key>",
        region="cn-north-1",
        addressing_style="path",
    )
    url, expires_at = storage.presign_get("exports/abc/sop-review-abc.xlsx", 86400)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert query["X-Amz-Expires"] == ["86400"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert "X-Amz-Signature" in query
    assert parsed.path == "/<bucket>/exports/abc/sop-review-abc.xlsx"
    delta = expires_at - datetime.now(timezone.utc).replace(tzinfo=None)
    assert timedelta(hours=23, minutes=59) < delta <= timedelta(hours=24)


def test_s3_presign_clamps_to_seven_days():
    storage = S3Storage(
        endpoint="https://storage.example.com",
        bucket="<bucket>",
        access_key="<access-key>",
        secret_key="<secret-key>",
    )
    url, _ = storage.presign_get("exports/a/b.xlsx", 30 * 24 * 3600)
    assert parse_qs(urlparse(url).query)["X-Amz-Expires"] == ["604800"]


def test_local_storage_roundtrip_and_signature(tmp_path):
    storage = LocalStorage(
        root=tmp_path, public_base_url="http://testserver", signing_secret="s3cr3t"
    )
    storage.put("exports/x/a.xlsx", b"hello", "application/octet-stream")
    assert storage.get("exports/x/a.xlsx") == b"hello"

    url, expires_at = storage.presign_get("exports/x/a.xlsx", 86400, "org-a", "site-1")
    query = parse_qs(urlparse(url).query)
    key, exp, sig = query["key"][0], int(query["exp"][0]), query["sig"][0]
    org, site = query["org_id"][0], query["site_id"][0]
    assert (org, site) == ("org-a", "site-1")
    storage.verify(key, exp, sig, org, site)  # 不抛即通过

    with pytest.raises(DownloadLinkInvalid):
        storage.verify(key, exp, "0" * 64, org, site)
    with pytest.raises(DownloadLinkInvalid):
        storage.verify(key, exp, sig, "org-b", site)  # 签名绑定租户
    with pytest.raises(DownloadLinkExpired):
        storage.verify(key, 1, sig, org, site)


def test_local_storage_blocks_path_traversal(tmp_path):
    storage = LocalStorage(root=tmp_path, public_base_url="http://x", signing_secret="s")
    with pytest.raises(ValueError):
        storage.put("../../etc/passwd", b"x", "text/plain")


def test_repo_has_no_real_bucket_name_or_cloud_credentials():
    """仓库里不允许出现真实桶名 / AK。"""

    patterns = [re.compile(r"AKIA[0-9A-Z]{16}"), re.compile(r"LTAI[0-9A-Za-z]{12,}")]
    offenders = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in {".py", ".md", ".toml", ".ini", ".txt", ".example"}:
            continue
        if ".venv" in path.parts or "__pycache__" in path.parts or "samples" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in patterns:
            if pattern.search(text):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == [], f"疑似凭证出现在：{offenders}"


# —— 队列 ——
def test_redis_queue_uses_lpush_and_brpop():
    fake = FakeRedis()
    queue = RedisQueue(fake, "sop:export:queue")
    queue.enqueue("export-1")
    queue.enqueue("export-2")
    assert ("lpush", "sop:export:queue", "export-1") in fake.commands
    assert queue.depth() == 2
    # LPUSH + BRPOP = 先进先出（左进右出），不是栈
    assert queue.pop(timeout=1) == "export-1"
    assert queue.pop(timeout=1) == "export-2"
    assert queue.pop(timeout=1) is None


# —— 并发席位 ——
def test_memory_limiter_caps_at_two():
    limiter = MemoryLimiter()
    assert limiter.reserve("u1", 2) is True
    assert limiter.reserve("u1", 2) is True
    assert limiter.reserve("u1", 2) is False
    assert limiter.count("u1") == 2
    limiter.release("u1")
    assert limiter.count("u1") == 1
    assert limiter.reserve("u1", 2) is True
    assert limiter.count("u2") == 0


def test_redis_limiter_uses_incr_expire_and_never_goes_negative():
    fake = FakeRedis()
    limiter = RedisLimiter(fake, prefix="sop:export:active", ttl_seconds=1800)
    assert limiter.reserve("u1", 2) is True
    assert limiter.reserve("u1", 2) is True
    assert limiter.reserve("u1", 2) is False
    assert limiter.count("u1") == 2
    assert fake.ttls["sop:export:active:u1"] == 1800

    limiter.release("u1")
    limiter.release("u1")
    limiter.release("u1")  # 多释放一次不能变成负数把用户永久锁死
    assert limiter.count("u1") == 0
