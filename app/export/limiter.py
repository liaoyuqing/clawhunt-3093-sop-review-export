"""并发席位：同一用户同时最多 2 个进行中的导出任务。

双保险（需求要求「第 3 个被拒」，同时不能在失败路径上把用户永久锁死）：
1. **数据库**里按状态计数 —— 权威口径，宕机/重启后仍然正确；
2. **Redis** 里的 `INCR` + `EXPIRE`（30 分钟兜底 TTL）—— 快速路径，防止并发提交
   同时穿过数据库计数。

任务结束（done / failed / 异常）在 `finally` 里释放席位。
"""

from __future__ import annotations

import threading
from typing import Protocol

from app.config import QUEUE_REDIS, Settings


class ConcurrencyLimiter(Protocol):
    name: str

    def reserve(self, user_id: str, limit: int) -> bool: ...

    def release(self, user_id: str) -> None: ...

    def count(self, user_id: str) -> int: ...


class MemoryLimiter:
    """测试/单进程用。"""

    name = "memory"

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def reserve(self, user_id: str, limit: int) -> bool:
        with self._lock:
            current = self._counts.get(user_id, 0)
            if current >= limit:
                return False
            self._counts[user_id] = current + 1
            return True

    def release(self, user_id: str) -> None:
        with self._lock:
            current = self._counts.get(user_id, 0)
            self._counts[user_id] = max(0, current - 1)

    def count(self, user_id: str) -> int:
        with self._lock:
            return self._counts.get(user_id, 0)


class RedisLimiter:
    """生产用：瞬时并发先去 Redis 抢位，DB 计数再兜一次。"""

    name = "redis"

    def __init__(self, client, prefix: str = "sop:export:active", ttl_seconds: int = 1800) -> None:
        self._client = client
        self._prefix = prefix
        self._ttl = ttl_seconds

    def _key(self, user_id: str) -> str:
        return f"{self._prefix}:{user_id}"

    def reserve(self, user_id: str, limit: int) -> bool:
        key = self._key(user_id)
        value = int(self._client.incr(key))
        self._client.expire(key, self._ttl)
        if value > limit:
            self._client.decr(key)
            return False
        return True

    def release(self, user_id: str) -> None:
        key = self._key(user_id)
        current = int(self._client.decr(key))
        if current < 0:
            # 既有计数被 TTL 清掉后再释放，避免出现负数把后续提交永久挡死
            self._client.set(key, 0, ex=self._ttl)

    def count(self, user_id: str) -> int:
        return int(self._client.get(self._key(user_id)) or 0)


def build_limiter(settings: Settings):
    if settings.queue_mode == QUEUE_REDIS:
        from app.export.queue import build_redis_client

        return RedisLimiter(
            build_redis_client(settings),
            prefix=settings.active_key_prefix,
            ttl_seconds=settings.active_key_ttl_seconds,
        )
    return MemoryLimiter()


__all__ = ["ConcurrencyLimiter", "MemoryLimiter", "RedisLimiter", "build_limiter"]
