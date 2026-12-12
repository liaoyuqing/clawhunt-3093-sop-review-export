"""配置：一切可配参数与密钥只从环境变量读取。

设计约束（需求原文）：
- 对象存储的桶名与访问凭证 *只* 从环境变量读取，代码与仓库内不得出现真值；
- 因此本模块只做「读环境变量 + 校验」，不含任何默认桶名 / 密钥。

环境变量清单见 README「生产配置」一节。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping

STORAGE_LOCAL = "local"
STORAGE_S3 = "s3"
QUEUE_MEMORY = "memory"
QUEUE_INLINE = "inline"
QUEUE_REDIS = "redis"

DEFAULT_ROW_LIMIT = 50_000
DEFAULT_MAX_ACTIVE_PER_USER = 2
DEFAULT_LINK_TTL_SECONDS = 86_400  # 24 小时
DEFAULT_ACTIVE_KEY_TTL_SECONDS = 1_800  # 并发席位兜底 TTL


class ConfigError(RuntimeError):
    """环境变量缺失或非法。"""


def _env_bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(env: Mapping[str, str], name: str, default: int, *, minimum: int = 0) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - 配置错误路径
        raise ConfigError(f"{name} 必须是整数，当前值非法") from exc
    if value < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}")
    return value


@dataclass(frozen=True)
class Settings:
    """运行期设置。实例只由 :func:`load_settings` 创建。"""

    database_url: str = "sqlite+pysqlite:///:memory:"
    storage_backend: str = STORAGE_LOCAL
    queue_mode: str = QUEUE_MEMORY

    # 对象存储：桶名与凭证 —— 只从环境变量来，无默认值
    bucket: str = ""
    s3_endpoint: str = ""
    s3_region: str = ""
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_addressing_style: str = "path"  # path | virtual

    # 本地存储（仅开发/测试；生产用客户自有对象存储）
    local_dir: Path = field(default_factory=lambda: Path(".var/objects"))

    # 下载链接
    public_base_url: str = "http://127.0.0.1:8000"
    link_ttl_seconds: int = DEFAULT_LINK_TTL_SECONDS
    signing_secret: str = ""

    # 限额
    row_limit: int = DEFAULT_ROW_LIMIT
    max_active_jobs_per_user: int = DEFAULT_MAX_ACTIVE_PER_USER
    active_key_ttl_seconds: int = DEFAULT_ACTIVE_KEY_TTL_SECONDS

    # 队列
    redis_url: str = "redis://127.0.0.1:6379/0"
    queue_key: str = "sop:export:queue"
    active_key_prefix: str = "sop:export:active"

    # 开发便利：提交后是否同步执行（仅测试/演示用）
    inline_sync: bool = False

    def __post_init__(self) -> None:
        if self.storage_backend not in {STORAGE_LOCAL, STORAGE_S3}:
            raise ConfigError("SOP_EXPORT_STORAGE 只能是 local 或 s3")
        if self.queue_mode not in {QUEUE_MEMORY, QUEUE_INLINE, QUEUE_REDIS}:
            raise ConfigError("SOP_EXPORT_QUEUE 只能是 memory / inline / redis")
        if self.storage_backend == STORAGE_S3:
            missing = [
                name
                for name, value in (
                    ("SOP_EXPORT_BUCKET", self.bucket),
                    ("SOP_EXPORT_S3_ENDPOINT", self.s3_endpoint),
                    ("SOP_EXPORT_S3_ACCESS_KEY", self.s3_access_key),
                    ("SOP_EXPORT_S3_SECRET_KEY", self.s3_secret_key),
                )
                if not value
            ]
            if missing:
                raise ConfigError(
                    "对象存储配置缺失（只从环境变量读取）：" + ", ".join(missing)
                )
        if self.row_limit <= 0:
            raise ConfigError("SOP_EXPORT_ROW_LIMIT 必须为正整数")

    @property
    def active_key_ttl(self) -> int:
        return self.active_key_ttl_seconds


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """从环境变量构造设置。

    :param env: 注入用的环境映射（测试用），默认取 `os.environ`。
    """

    env = os.environ if env is None else env
    database_url = env.get("SOP_EXPORT_DATABASE_URL") or env.get(
        "DATABASE_URL", "sqlite+pysqlite:///:memory:"
    )
    local_dir = Path(env.get("SOP_EXPORT_LOCAL_DIR", ".var/objects"))
    signing_secret = env.get("SOP_EXPORT_SIGNING_SECRET", "")
    if len(signing_secret) < 32:
        raise ConfigError(
            "SOP_EXPORT_SIGNING_SECRET is required: set it in the environment (min 32 chars)"
        )

    return Settings(
        database_url=database_url,
        storage_backend=(env.get("SOP_EXPORT_STORAGE") or STORAGE_LOCAL).strip().lower(),
        queue_mode=(env.get("SOP_EXPORT_QUEUE") or QUEUE_MEMORY).strip().lower(),
        bucket=env.get("SOP_EXPORT_BUCKET", ""),
        s3_endpoint=env.get("SOP_EXPORT_S3_ENDPOINT", ""),
        s3_region=env.get("SOP_EXPORT_S3_REGION", ""),
        s3_access_key=env.get("SOP_EXPORT_S3_ACCESS_KEY", ""),
        s3_secret_key=env.get("SOP_EXPORT_S3_SECRET_KEY", ""),
        s3_addressing_style=(env.get("SOP_EXPORT_S3_ADDRESSING") or "path").strip().lower(),
        local_dir=local_dir,
        public_base_url=env.get("SOP_EXPORT_PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
        link_ttl_seconds=_env_int(env, "SOP_EXPORT_LINK_TTL_SECONDS", DEFAULT_LINK_TTL_SECONDS, minimum=1),
        signing_secret=signing_secret,
        row_limit=_env_int(env, "SOP_EXPORT_ROW_LIMIT", DEFAULT_ROW_LIMIT, minimum=1),
        max_active_jobs_per_user=_env_int(
            env, "SOP_EXPORT_MAX_ACTIVE_JOBS", DEFAULT_MAX_ACTIVE_PER_USER, minimum=1
        ),
        active_key_ttl_seconds=_env_int(
            env, "SOP_EXPORT_ACTIVE_KEY_TTL", DEFAULT_ACTIVE_KEY_TTL_SECONDS, minimum=60
        ),
        redis_url=env.get("SOP_EXPORT_REDIS_URL") or env.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
        queue_key=env.get("SOP_EXPORT_QUEUE_KEY", "sop:export:queue"),
        active_key_prefix=env.get("SOP_EXPORT_ACTIVE_KEY_PREFIX", "sop:export:active"),
        inline_sync=_env_bool(env, "SOP_EXPORT_INLINE_SYNC", False),
    )


def settings_with(settings: Settings, **changes: object) -> Settings:
    """测试辅助：在既有设置上覆盖字段（仍走 :class:`Settings` 校验）。"""

    return replace(settings, **changes)  # type: ignore[arg-type]
