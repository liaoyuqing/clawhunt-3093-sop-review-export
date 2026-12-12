"""生成仓库内的样例文件（虚构数据）：

    python scripts/generate_sample.py

产出：
- `samples/sop-review-sample.xlsx`（4 个工作表）
- `samples/sop-review-sample.zip`（4 个 csv 打包，CSV 格式的等价样例）
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from openpyxl import load_workbook  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import build_engine, build_session_factory  # noqa: E402
from app.export.columns import SHEET_ORDER, headers, numeric_headers  # noqa: E402
from app.export.csv_zip import render_csv_zip, zip_entry_names  # noqa: E402
from app.export.queries import ExportQuery, build_dataset, total_rows  # noqa: E402
from app.export.xlsx_writer import write_workbook  # noqa: E402
from app.models import Base  # noqa: E402
from app.seed import (  # noqa: E402
    ORG_ID,
    SAMPLE_DATE_FROM,
    SAMPLE_DATE_TO,
    build_fictional_dataset,
    sample_expectation,
)

SAMPLES = ROOT / "samples"


def main() -> int:
    settings = Settings(database_url="sqlite+pysqlite:///:memory:")
    engine = build_engine(settings)
    Base.metadata.create_all(engine)
    factory = build_session_factory(engine)

    session = factory()
    try:
        build_fictional_dataset(session)
        query = ExportQuery(
            org_id=ORG_ID,
            template_id="tpl-0001",
            version_no=None,
            date_from=SAMPLE_DATE_FROM,
            date_to=SAMPLE_DATE_TO,
        )
        dataset = build_dataset(session, query)
    finally:
        session.close()

    SAMPLES.mkdir(parents=True, exist_ok=True)
    xlsx_path = write_workbook(dataset, SAMPLES / "sop-review-sample.xlsx")
    zip_path = SAMPLES / "sop-review-sample.zip"
    zip_path.write_bytes(render_csv_zip(dataset))

    # 打印仓库内相对路径（samples/xxx），避免把本机绝对路径写进证据日志
    xlsx_rel = xlsx_path.relative_to(ROOT).as_posix()
    zip_rel = zip_path.relative_to(ROOT).as_posix()
    print(
        f"xlsx: {xlsx_rel}  bytes={xlsx_path.stat().st_size}  "
        f"sha256={hashlib.sha256(xlsx_path.read_bytes()).hexdigest()}"
    )
    print(
        f"zip : {zip_rel}  bytes={zip_path.stat().st_size}  "
        f"sha256={hashlib.sha256(zip_path.read_bytes()).hexdigest()}"
    )
    print(f"rows: total={total_rows(dataset)}")
    for sheet in SHEET_ORDER:
        print(f"  {sheet}: rows={len(dataset[sheet])} numeric_cols={numeric_headers(sheet)}")

    wb = load_workbook(xlsx_path, data_only=False)
    print("sheetnames:", wb.sheetnames)
    ws = wb["步骤明细"]
    duration_idx = headers("步骤明细").index("耗时(分钟)") + 1
    total = 0
    numeric_cells = 0
    for row in ws.iter_rows(min_row=2, min_col=duration_idx, max_col=duration_idx):
        cell = row[0]
        assert cell.data_type == "n", f"单元格不是数值：{cell.coordinate} -> {cell.data_type}"
        numeric_cells += 1
        total += cell.value
    print(f"耗时(分钟) 列：{numeric_cells} 个数值单元格，SUM={total}")

    expected = sample_expectation()
    assert total == expected["step_duration_sum"], (total, expected)
    assert ws.max_row == expected["step_rows"] + 1, (ws.max_row, expected)
    print("expectation:", expected)
    print("zip entries:", zip_entry_names(zip_path.read_bytes()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
