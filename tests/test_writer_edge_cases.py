"""渲染边界：空表、文本型数字、None 值、金额之外的 Decimal。"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime
from decimal import Decimal

from openpyxl import load_workbook

from app.export.columns import SHEET_COLUMNS, SHEET_ORDER
from app.export.csv_zip import render_csv_zip
from app.export.renderer import FORMAT_CSV, FORMAT_XLSX, render
from app.export.xlsx_writer import render_xlsx, to_cell_value, to_number


def test_empty_dataset_keeps_all_four_sheets_with_headers():
    empty = {sheet: [] for sheet in SHEET_ORDER}
    wb = load_workbook(io.BytesIO(render_xlsx(empty)))
    assert wb.sheetnames == list(SHEET_ORDER)
    for sheet in SHEET_ORDER:
        assert [c.value for c in wb[sheet][1]] == [c.header for c in SHEET_COLUMNS[sheet]]
        assert wb[sheet].max_row == 1


def test_numeric_strings_from_upstream_become_numbers():
    dataset = {
        "概览": [
            {
                "template_code": "SOP-T-001",
                "template_name": "会员接待标准流程",
                "version_no": "v1",
                "instance_total": "12",           # 上游 JSON 里的字符串
                "instance_done": 10,
                "instance_timeout": Decimal("2"),
                "step_skipped": None,             # 空值不能留空，否则 SUM 会错
                "avg_duration_minutes": "33.5",
                "timeout_rate_pct": 16.666,
            }
        ],
        "步骤明细": [],
        "跳过原因分布": [],
        "超时实例清单": [],
    }
    wb = load_workbook(io.BytesIO(render_xlsx(dataset)))
    ws = wb["概览"]
    values = {c.value for c in ws[2]}
    assert 12 in values and 10 in values and 2 in values and 0 in values
    for cell in ws[2][3:]:
        assert cell.data_type == "n", f"{cell.coordinate} 应为数值"


def test_to_number_handles_commas_and_blanks():
    assert to_number("1,234", "int") == 1234
    assert to_number("", "int") == 0
    assert to_number(None, "float") == 0.0
    assert to_number(True, "int") == 1
    assert to_cell_value(True, "bool") == "是"
    assert to_cell_value(None, "text") == ""


def test_render_dispatch_sets_file_names_and_mime():
    dataset = {sheet: [] for sheet in SHEET_ORDER}
    xlsx = render(FORMAT_XLSX, dataset, "abc")
    assert xlsx.file_name == "sop-review-abc.xlsx"
    assert xlsx.data[:2] == b"PK"
    assert xlsx.rows == 0

    csv_zip = render(FORMAT_CSV, dataset, "abc")
    assert csv_zip.file_name == "sop-review-abc.zip"
    assert csv_zip.data[:2] == b"PK"
    assert csv_zip.content_type == "application/zip"


def test_csv_numeric_columns_are_plain_numbers_without_bom_in_values():
    dataset = {sheet: [] for sheet in SHEET_ORDER}
    dataset["步骤明细"] = [
        {
            "instance_id": "inst-0001",
            "template_code": "SOP-T-001",
            "template_name": "会员接待标准流程",
            "seq": 3,
            "step_name": "需求确认",
            "owner_role": "会籍顾问",
            "status": "done",
            "started_at": datetime(2026, 11, 1, 9, 0),
            "finished_at": datetime(2026, 11, 1, 9, 20),
            "duration_minutes": 20,
            "is_timeout": False,
            "is_skipped": True,
        }
    ]
    data = render_csv_zip(dataset)

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == [f"{sheet}.csv" for sheet in SHEET_ORDER]
        for name in archive.namelist():
            raw = archive.read(name)
            assert raw.startswith(b"\xef\xbb\xbf"), f"{name} 应以 BOM 开头"
            assert raw.count(b"\xef\xbb\xbf") == 1, f"{name} 的 BOM 只能在文件头出现一次"
        steps = archive.read("步骤明细.csv").decode("utf-8-sig")

    rows = list(csv.reader(io.StringIO(steps)))
    header, row = rows[0], rows[1]
    assert header[9] == "耗时(分钟)"
    assert row[9] == "20"  # 纯数字文本，不是 20.00 / "20"
    assert row[10] == "否"
    assert row[11] == "是"
