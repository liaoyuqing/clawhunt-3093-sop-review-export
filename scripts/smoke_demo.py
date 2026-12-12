"""端到端冒烟：TestClient + 同步执行 + 临时目录存储。

    python scripts/smoke_demo.py

演示内容：提交 xlsx 导出 -> 状态 done -> 下载并校验四个工作表 / 数值可求和；
再提交 csv 导出 -> 校验 zip 内四个中文 csv。输出即 docs/evidence/smoke.txt 的内容。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from fastapi.testclient import TestClient
from openpyxl import load_workbook

os.environ.setdefault("SOP_EXPORT_SIGNING_SECRET", "smoke-test-" + "x" * 32)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402
from app.export.columns import SHEET_ORDER, headers  # noqa: E402
from app.export.csv_zip import zip_entry_names  # noqa: E402
from app.main import create_app  # noqa: E402
from app.seed import ORG_ID, build_fictional_dataset, sample_expectation  # noqa: E402

HEADERS = {"X-User-Id": "user-001", "X-Org-Id": ORG_ID, "X-Roles": "sop_reviewer"}


def _download(client: TestClient, url: str) -> bytes:
    parsed = urlparse(url)
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.content


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        settings = load_settings({
            "SOP_EXPORT_DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "SOP_EXPORT_STORAGE": "local",
            "SOP_EXPORT_LOCAL_DIR": str(Path(tmp) / "objects"),
            "SOP_EXPORT_QUEUE": "memory",
            "SOP_EXPORT_INLINE_SYNC": "1",
            "SOP_EXPORT_SIGNING_SECRET": "smoke-test-" + "x" * 32,
            "SOP_EXPORT_PUBLIC_BASE_URL": "http://testserver",
        })
        app = create_app(settings)
        session = app.state.session_factory()
        try:
            build_fictional_dataset(session)
        finally:
            session.close()
        client = TestClient(app)

        payload = {
            "template_id": "tpl-0001",
            "from": "2026-11-01T00:00:00",
            "to": "2026-11-30T23:59:59",
            "format": "xlsx",
        }
        created = client.post("/api/sop-review/exports", json=payload, headers=HEADERS)
        assert created.status_code == 202, created.text
        print("POST /api/sop-review/exports ->", created.status_code)
        print(json.dumps(created.json(), ensure_ascii=False, indent=2))
        export_id = created.json()["export_id"]

        status = client.get(f"/api/sop-review/exports/{export_id}", headers=HEADERS)
        body = status.json()
        print("GET  /api/sop-review/exports/{id} ->", status.status_code)
        print(json.dumps({k: body[k] for k in ("status", "rows", "file_name", "file_size_bytes",
                                                "download_expires_in_seconds")}, ensure_ascii=False))
        assert body["status"] == "done" and body["download_url"]

        data = _download(client, body["download_url"])
        wb = load_workbook(io.BytesIO(data))
        print("xlsx bytes =", len(data), "sha256 =", hashlib.sha256(data).hexdigest(), "sheets =", wb.sheetnames)
        assert list(wb.sheetnames) == list(SHEET_ORDER)
        steps = wb["步骤明细"]
        duration_idx = headers("步骤明细").index("耗时(分钟)") + 1
        values = [row[0].value for row in steps.iter_rows(min_row=2, min_col=duration_idx, max_col=duration_idx)]
        assert all(isinstance(v, (int, float)) for v in values)
        print("步骤明细 rows =", steps.max_row - 1, "耗时(分钟) SUM =", sum(values),
              "numeric cells =", len(values))
        assert sum(values) == sample_expectation()["step_duration_sum"]

        payload["format"] = "csv"
        created = client.post("/api/sop-review/exports", json=payload, headers=HEADERS)
        assert created.status_code == 202, created.text
        export_id = created.json()["export_id"]
        body = client.get(f"/api/sop-review/exports/{export_id}", headers=HEADERS).json()
        assert body["status"] == "done" and body["file_name"].endswith(".zip")
        zip_bytes = _download(client, body["download_url"])
        print("csv zip bytes =", len(zip_bytes), "sha256 =", hashlib.sha256(zip_bytes).hexdigest(),
              "entries =", zip_entry_names(zip_bytes))
        assert len(zip_entry_names(zip_bytes)) == 4

        print("SMOKE OK: status/done download/xlsx|zip 四表/数值求和 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())