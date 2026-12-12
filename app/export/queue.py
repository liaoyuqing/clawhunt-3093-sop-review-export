"""任务队列。

需求：后台任务经 **Redis 队列** 生成文件。三种实现共用一套接口：

- `RedisQueue`：生产用。`LPUSH <queue_key> <export_id>`，worker 侧 `BRPOP` 阻塞消费；
- `MemoryQueue`：测试用，只记录入队 id，不执行；
- `InlineThreadQueue`：本地演示用，提交到单线程池立即执行（README 明确标注仅开发）。

切换只看环境变量 `SOP_EXPORT_QUEUE`（memory / inline / redis），代码不改。
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Protocol

from app.config import QUEUE_INLINE, QUEUE_MEMORY, QUEUE_REDIS, Settings

logger = logging.getLogger(__name__)


class ExportQueue(Protocol):
    name: str

    def enqueue(self, export_id: str) -> None: ...


class MemoryQueue:
    """测试替身：记录入队顺序，便于断言「提交后确实入队」。"""

    name = "memory"

    def __init__(self) -> None:
        self.items: list[str] = []
        self._lock = threading.Lock()

    def enqueue(self, export_id: str) -> None:
        with self._lock:
            self.items.append(export_id)

    def drain(self) -> list[str]:
        with self._lock:
            items, self.items = self.items, []
        return items


class InlineThreadQueue:
    """仅开发/演示：单线程池后台执行，避免请求阻塞。"""

    name = "inline"

    def __init__(self, runner: Callable[[str], None]) -> None:
        self._runner = runner
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sop-export")

    def enqueue(self, export_id: str) -> None:
        self._pool.submit(self._run, export_id)

    def _run(self, export_id: str) -> None:
        try:
            self._runner(export_id)
        except Exception:  # pragma: no cover - worker 内部已记录失败状态
            logger.exception("导出任务执行异常 export_id=%s", export_id)

    def shutdown(self, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait)


class RedisQueue:
    """生产队列：LPUSH 入队，worker BRPOP 消费。

    Redis 只承担「排队」，任务状态仍以数据库为准（进程崩溃不丢状态、可重放），
    这是 Redis 做队列时最容易被忽略的一致性点。
    """

    name = "redis"

    def __init__(self, client, queue_key: str) -> None:
        self._client = client
        self._key = queue_key

    @property
    def key(self) -> str:
        return self._key

    def enqueue(self, export_id: str) -> None:
        self._client.lpush(self._key, export_id)

    def pop(self, timeout: int = 5) -> str | None:
        result = self._client.brpop([self._key], timeout=timeout)
        if not result:
            return None
        payload = result[1]
        return payload.decode() if isinstance(payload, bytes) else str(payload)

    def depth(self) -> int:
        return int(self._client.llen(self._key))


def build_redis_client(settings: Settings):
    from redis import Redis

    return Redis.from_url(settings.redis_url, decode_responses=False)


def build_queue(settings: Settings, runner: Callable[[str], None]) -> ExportQueue:
    if settings.queue_mode == QUEUE_REDIS:
        return RedisQueue(build_redis_client(settings), settings.queue_key)
    if settings.queue_mode == QUEUE_INLINE:
        return InlineThreadQueue(runner)
    if settings.queue_mode == QUEUE_MEMORY:
        return MemoryQueue()
    raise ValueError(f"未知队列模式：{settings.queue_mode}")


__all__ = [
    "ExportQueue",
    "InlineThreadQueue",
    "MemoryQueue",
    "RedisQueue",
    "build_queue",
    "build_redis_client",
]
