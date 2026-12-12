"""后台 worker：从 Redis 队列取任务并生成文件。

启动：
    SOP_EXPORT_QUEUE=redis python -m app.export.worker

行为：`BRPOP sop:export:queue` 阻塞取任务 -> 调 `ExportService.run`。
任务状态在数据库里，进程崩溃后任务仍是 queued，重启 worker 会继续消费（Redis 里没丢）。
"""

from __future__ import annotations

import logging
import signal
import sys

from app.config import QUEUE_REDIS, load_settings
from app.db import build_engine, build_session_factory
from app.errors import ConfigError
from app.export.limiter import build_limiter
from app.export.queue import RedisQueue, build_redis_client
from app.export.service import ExportService
from app.export.storage import build_storage
from app.models import Base

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("sop-export-worker")

_running = True


def _stop(_signum, _frame) -> None:  # noqa: ANN001
    global _running
    _running = False
    logger.info("收到停止信号，当前任务结束后退出")


def main() -> int:
    settings = load_settings()
    if settings.queue_mode != QUEUE_REDIS:
        raise ConfigError("worker 只跑 Redis 队列；请设置 SOP_EXPORT_QUEUE=redis")

    engine = build_engine(settings)
    if settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(engine)
    session_factory = build_session_factory(engine)
    queue = RedisQueue(build_redis_client(settings), settings.queue_key)
    service = ExportService(
        settings=settings,
        session_factory=session_factory,
        storage=build_storage(settings),
        queue=queue,
        limiter=build_limiter(settings),
    )

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    logger.info("worker 启动，监听队列 %s", settings.queue_key)

    while _running:
        export_id = queue.pop(timeout=5)
        if export_id is None:
            continue
        logger.info("开始处理导出任务 %s", export_id)
        service.run(export_id)
        logger.info("导出任务处理结束 %s", export_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
