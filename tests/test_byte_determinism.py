"""字节确定性：同一数据集连续导出两次，xlsx 与 csv zip 的 sha256 必须相同。"""

from __future__ import annotations

import hashlib

from app.export.csv_zip import render_csv_zip
from app.export.queries import ExportQuery, build_dataset
from app.export.xlsx_writer import render_xlsx
from app.seed import ORG_ID, SAMPLE_DATE_FROM, SAMPLE_DATE_TO


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_two_exports_are_byte_identical(seeded):
    query = ExportQuery(
        org_id=ORG_ID,
        template_id="tpl-0001",
        version_no=None,
        date_from=SAMPLE_DATE_FROM,
        date_to=SAMPLE_DATE_TO,
    )
    dataset = build_dataset(seeded, query)

    xlsx_a = render_xlsx(dataset)
    xlsx_b = render_xlsx(dataset)
    zip_a = render_csv_zip(dataset)
    zip_b = render_csv_zip(dataset)

    print(f"CASE xlsx_sha256={_sha256(xlsx_a)}")
    print(f"CASE csv_zip_sha256={_sha256(zip_a)}")

    assert _sha256(xlsx_a) == _sha256(xlsx_b)
    assert _sha256(zip_a) == _sha256(zip_b)
    assert xlsx_a == xlsx_b
    assert zip_a == zip_b
