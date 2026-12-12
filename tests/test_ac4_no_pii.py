"""AC4：导出文件不包含手机号、证件号等个人敏感字段（xlsx 与 csv(zip) 两份都断言）。

源表 `sop_instances` 里**确实存着**手机号与证件号（虚构值），所以这个测试不是
空转——只要有人把取数改成 `SELECT *` 或往导出里加一列，就会红。
"""

from __future__ import annotations

import io
import re
import zipfile

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select

from app.export.columns import FORBIDDEN_HEADER_TERMS, PII_VALUE_PATTERNS, SHEET_ORDER
from app.export.csv_zip import render_csv_zip
from app.export.queries import ExportQuery, build_dataset
from app.export.xlsx_writer import render_xlsx
from app.models import SopInstance
from app.seed import (
    FICTIONAL_ID_CARDS,
    FICTIONAL_PHONES,
    ORG_ID,
    SAMPLE_DATE_FROM,
    SAMPLE_DATE_TO,
)

PII_REGEXES = {name: re.compile(pattern) for name, pattern in PII_VALUE_PATTERNS}


def assert_header_clean(headers: list[str], where: str) -> None:
    for header in headers:
        for term in FORBIDDEN_HEADER_TERMS:
            assert term not in header, f"{where} 的表头出现敏感字段「{term}」：{header}"


def scan_values(values: list[str], where: str) -> None:
    for value in values:
        for name, regex in PII_REGEXES.items():
            assert not regex.search(value), f"{where} 的单元格出现疑似 {name} 的值：{value}"
    for phone in FICTIONAL_PHONES:
        for value in values:
            assert phone not in value, f"{where} 泄漏了虚构手机号 {phone}"


@pytest.fixture
def dataset(seeded):
    return build_dataset(
        seeded,
        ExportQuery(
            org_id=ORG_ID,
            template_id="tpl-0001",
            version_no=None,
            date_from=SAMPLE_DATE_FROM,
            date_to=SAMPLE_DATE_TO,
        ),
    )


def test_source_table_really_contains_pii(seeded):
    """前提校验：源表有 PII，导出的「干净」才有意义。"""

    phones = seeded.execute(select(func.count()).select_from(SopInstance)).scalar_one()
    assert phones == 13
    sample_phone = seeded.execute(select(SopInstance.member_phone).limit(1)).scalar_one()
    assert re.fullmatch(r"1[3-9]\d{9}", sample_phone)
    sample_id = seeded.execute(select(SopInstance.member_id_card).limit(1)).scalar_one()
    assert re.fullmatch(r"\d{17}[\dXx]", sample_id)


def test_xlsx_headers_contain_no_pii_columns(dataset):
    wb = load_workbook(io.BytesIO(render_xlsx(dataset)))
    assert wb.sheetnames == list(SHEET_ORDER)
    for sheet in SHEET_ORDER:
        headers = [cell.value for cell in wb[sheet][1]]
        assert_header_clean(headers, f"xlsx/{sheet}")
        for forbidden in ("手机号", "证件号", "身份证", "member_phone", "member_id_card"):
            assert forbidden not in headers


def test_xlsx_cell_values_contain_no_pii(dataset):
    wb = load_workbook(io.BytesIO(render_xlsx(dataset)))
    values: list[str] = []
    for sheet in SHEET_ORDER:
        for row in wb[sheet].iter_rows(values_only=True):
            values.extend(str(v) for v in row if v not in (None, ""))
    assert len(values) > 100
    scan_values(values, "xlsx")


def test_csv_zip_headers_and_values_contain_no_pii(dataset):
    from app.export.csv_zip import zip_entry_names

    data = render_csv_zip(dataset)
    assert zip_entry_names(data) == [f"{sheet}.csv" for sheet in SHEET_ORDER]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for sheet in SHEET_ORDER:
            text = archive.read(f"{sheet}.csv").decode("utf-8-sig")
            lines = text.splitlines()
            headers = lines[0].split(",")
            assert_header_clean([h.strip('"') for h in headers], f"csv/{sheet}")
            scan_values(lines, f"csv/{sheet}")


def test_dataset_keys_contain_no_pii(dataset):
    """数据层兜底：即使取数阶段就漏进了字段，列名本身也不得出现敏感词。"""

    for sheet, rows in dataset.items():
        for row in rows:
            keys = " ".join(row.keys())
            for term in FORBIDDEN_HEADER_TERMS:
                assert term not in keys, f"{sheet} 的数据集字段出现敏感词「{term}」"


def test_pii_scanner_catches_a_deliberate_leak(dataset):
    """反例：如果真把 PII 塞进导出，扫描器必须能抓到（防止测试假绿）。"""

    leaky = {sheet: list(rows) for sheet, rows in dataset.items()}
    leaky["步骤明细"] = leaky["步骤明细"] + [
        {
            "instance_id": "inst-leak",
            "template_code": "SOP-T-001",
            "template_name": "会员接待标准流程",
            "seq": 99,
            "step_name": f"备注：会员电话 {FICTIONAL_PHONES[0]}",
            "owner_role": "前台主管",
            "status": "done",
            "started_at": None,
            "finished_at": None,
            "duration_minutes": 1,
            "is_timeout": False,
            "is_skipped": False,
        }
    ]
    wb = load_workbook(io.BytesIO(render_xlsx(leaky)))
    values = [
        str(v)
        for row in wb["步骤明细"].iter_rows(values_only=True)
        for v in row
        if v not in (None, "")
    ]
    with pytest.raises(AssertionError):
        scan_values(values, "leaky-xlsx")
