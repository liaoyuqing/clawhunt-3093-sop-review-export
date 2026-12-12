"""AC1：样例 xlsx 有 4 个工作表，列名为中文，数值列可直接求和。

断言对象是**仓库里的样例文件**（samples/sop-review-sample.xlsx），
不是内存里临时生成的——评审打开的文件与测试断言的文件必须是同一个。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.export.columns import (
    SHEET_COLUMNS,
    SHEET_OVERVIEW,
    SHEET_SKIP,
    SHEET_STEPS,
    SHEET_TIMEOUT,
)
from app.export.queries import ExportQuery, build_dataset, total_rows
from app.seed import (
    DEMO_TEMPLATE_CODE,
    ORG_ID,
    SAMPLE_DATE_FROM,
    SAMPLE_DATE_TO,
    sample_expectation,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_XLSX = ROOT / "samples" / "sop-review-sample.xlsx"

EXPECTED_SHEETS = [SHEET_OVERVIEW, SHEET_STEPS, SHEET_SKIP, SHEET_TIMEOUT]
EXPECTED_SHEETS_LITERAL = ["概览", "步骤明细", "跳过原因分布", "超时实例清单"]

EXPECTED_HEADERS: dict[str, list[str]] = {
    SHEET_OVERVIEW: [
        "模板编号",
        "模板名称",
        "版本号",
        "实例总数",
        "完成实例数",
        "超时实例数",
        "跳过步骤数",
        "平均完成时长(分钟)",
        "超时率(%)",
    ],
    SHEET_STEPS: [
        "实例ID",
        "模板编号",
        "模板名称",
        "步骤序号",
        "步骤名称",
        "负责人角色",
        "状态",
        "开始时间",
        "结束时间",
        "耗时(分钟)",
        "是否超时",
        "是否跳过",
    ],
    SHEET_SKIP: ["跳过原因", "次数", "占比(%)", "涉及实例数"],
    SHEET_TIMEOUT: ["实例ID", "会所", "负责人角色", "超时步骤", "超时分钟数"],
}

#: 样例的精确数字（虚构数据计划见 app/seed.py）
EXPECTED_STEP_ROWS = 54
EXPECTED_OVERVIEW_ROWS = 2
EXPECTED_SKIP_ROWS = 2
EXPECTED_TIMEOUT_ROWS = 3
EXPECTED_TIMEOUT_MINUTES = 90
EXPECTED_DURATION_SUM = 469


def _workbook():
    assert SAMPLE_XLSX.exists(), f"样例文件缺失：{SAMPLE_XLSX}"
    return load_workbook(SAMPLE_XLSX, data_only=False)


def test_sample_file_exists_and_has_four_sheets():
    wb = _workbook()
    assert wb.sheetnames == EXPECTED_SHEETS
    assert wb.sheetnames == EXPECTED_SHEETS_LITERAL, "工作表名必须是需求给定的四个中文名"
    assert len(wb.sheetnames) == 4


@pytest.mark.parametrize("sheet", EXPECTED_SHEETS)
def test_column_headers_are_chinese_and_exact(sheet: str):
    wb = _workbook()
    ws = wb[sheet]
    headers = [cell.value for cell in ws[1]]
    assert headers == EXPECTED_HEADERS[sheet], f"{sheet} 表头与规格不一致"
    # 与代码里的列定义同源，防止两处漂移
    assert headers == [c.header for c in SHEET_COLUMNS[sheet]]
    for header in headers:
        assert isinstance(header, str)
        assert any("\u4e00" <= ch <= "\u9fff" for ch in header), f"非中文列名：{header}"


@pytest.mark.parametrize("sheet", EXPECTED_SHEETS)
def test_numeric_columns_are_written_as_numbers(sheet: str):
    wb = _workbook()
    ws = wb[sheet]
    headers = [cell.value for cell in ws[1]]
    numeric_idx = [
        i + 1 for i, spec in enumerate(SHEET_COLUMNS[sheet]) if spec.is_numeric
    ]
    assert numeric_idx, f"{sheet} 应有数值列"
    checked = 0
    for row in ws.iter_rows(min_row=2):
        for idx in numeric_idx:
            cell = row[idx - 1]
            assert cell.data_type == "n", (
                f"{sheet}!{cell.coordinate}={cell.value!r} 必须是数值（openpyxl data_type='n'），"
                f"实际是 {cell.data_type}（'s' 表示文本，Excel 里 SUM 得 0）"
            )
            assert isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool)
            checked += 1
    assert checked == (ws.max_row - 1) * len(numeric_idx)
    assert headers  # 表头非空


def test_numeric_columns_sum_directly():
    wb = _workbook()

    steps = wb[SHEET_STEPS]
    duration_idx = EXPECTED_HEADERS[SHEET_STEPS].index("耗时(分钟)") + 1
    duration_sum = sum(
        row[0].value
        for row in steps.iter_rows(min_row=2, min_col=duration_idx, max_col=duration_idx)
    )
    assert duration_sum == EXPECTED_DURATION_SUM

    timeouts = wb[SHEET_TIMEOUT]
    timeout_idx = EXPECTED_HEADERS[SHEET_TIMEOUT].index("超时分钟数") + 1
    timeout_sum = sum(
        row[0].value
        for row in timeouts.iter_rows(min_row=2, min_col=timeout_idx, max_col=timeout_idx)
    )
    assert timeout_sum == EXPECTED_TIMEOUT_MINUTES

    overview = wb[SHEET_OVERVIEW]
    total_idx = EXPECTED_HEADERS[SHEET_OVERVIEW].index("实例总数") + 1
    instance_total = sum(
        row[0].value
        for row in overview.iter_rows(min_row=2, min_col=total_idx, max_col=total_idx)
    )
    # 9 个实例 = v1 的 6 个 + v2 的 3 个
    assert instance_total == 9


def test_row_counts_match_fixture_plan():
    wb = _workbook()
    assert wb[SHEET_OVERVIEW].max_row - 1 == EXPECTED_OVERVIEW_ROWS
    assert wb[SHEET_STEPS].max_row - 1 == EXPECTED_STEP_ROWS
    assert wb[SHEET_SKIP].max_row - 1 == EXPECTED_SKIP_ROWS
    assert wb[SHEET_TIMEOUT].max_row - 1 == EXPECTED_TIMEOUT_ROWS


def test_sample_is_not_stale(seeded):
    """样例文件必须与当前取数逻辑一致：重新跑一遍数据集比对各表行数与求和。"""

    dataset = build_dataset(
        seeded,
        ExportQuery(
            org_id=ORG_ID,
            template_id="tpl-0001",
            version_no=None,
            date_from=SAMPLE_DATE_FROM,
            date_to=SAMPLE_DATE_TO,
        ),
    )
    expected = sample_expectation()
    assert total_rows(dataset) == 61 == expected["total_rows"]

    wb = _workbook()
    assert wb[SHEET_STEPS].max_row - 1 == len(dataset[SHEET_STEPS]) == EXPECTED_STEP_ROWS
    assert wb[SHEET_TIMEOUT].max_row - 1 == len(dataset[SHEET_TIMEOUT])
    assert wb[SHEET_SKIP].max_row - 1 == len(dataset[SHEET_SKIP])

    duration_idx = EXPECTED_HEADERS[SHEET_STEPS].index("耗时(分钟)") + 1
    file_sum = sum(
        row[0].value
        for row in wb[SHEET_STEPS].iter_rows(min_row=2, min_col=duration_idx, max_col=duration_idx)
    )
    assert file_sum == expected["step_duration_sum"] == sum(
        row["duration_minutes"] for row in dataset[SHEET_STEPS]
    )


def test_overview_metrics_are_numbers_and_consistent():
    wb = _workbook()
    ws = wb[SHEET_OVERVIEW]
    headers = [c.value for c in ws[1]]
    rows = [
        dict(zip(headers, [c.value for c in row])) for row in ws.iter_rows(min_row=2)
    ]
    assert [r["版本号"] for r in rows] == ["v1", "v2"]
    assert sum(r["实例总数"] for r in rows) == 9
    assert sum(r["完成实例数"] for r in rows) == 7
    assert sum(r["超时实例数"] for r in rows) == 2
    assert sum(r["跳过步骤数"] for r in rows) == 4
    for row in rows:
        # xlsx 里 0.0 读回来是 0（int），数值类型一致即可，关键是不能是字符串
        assert isinstance(row["平均完成时长(分钟)"], (int, float))
        assert isinstance(row["超时率(%)"], (int, float))
        assert 0 <= row["超时率(%)"] <= 100
