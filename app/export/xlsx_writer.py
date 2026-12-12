"""xlsx 渲染：4 个工作表，中文表头，数值列写数值类型。

AC1 的关键点：`ws.cell(value="12")` 会得到文本单元格，Excel 里 SUM 得 0。
因此所有 `int`/`float` 列都经过 :func:`to_number` 归一化后再写入，
openpyxl 才会把单元格标记为数值（data_type == "n"）。
"""

from __future__ import annotations

import re
import zipfile
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any, Mapping

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.export.columns import (
    BOOL,
    DATETIME,
    FLOAT,
    INT,
    SHEET_COLUMNS,
    SHEET_ORDER,
)

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=11)
THIN = Side(style="thin", color="BFBFBF")
CELL_BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
BOOL_TEXT = {True: "是", False: "否"}

# 字节确定性：文档属性与 zip 时间戳都固定，保证同一数据集两次导出的 sha256 相同。
FIXED_DOC_DATETIME = datetime(2026, 1, 1, 0, 0, 0)
FIXED_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
PRODUCER = "sop-review-export"
FIXED_W3CDTF = b"2026-01-01T00:00:00Z"
_CORE_MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")


def _fix_core_properties(data: bytes) -> bytes:
    """openpyxl 在 save 时会把 modified 改成当前时间，这里覆盖回固定值。"""

    return _CORE_MODIFIED.sub(rb"\g<1>" + FIXED_W3CDTF + rb"\g<2>", data)


def normalize_zip(data: bytes) -> bytes:
    """把 openpyxl / zipfile 产出的 zip 重打包成字节稳定的 zip。

    - 所有条目时间戳固定为 1980-01-01（zip 能表示的最早时间）；
    - 权限位固定 0o600；压缩算法固定 ZIP_DEFLATED；条目顺序沿用原顺序。
    """

    source = zipfile.ZipFile(BytesIO(data))
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in source.namelist():
            info = zipfile.ZipInfo(name, date_time=FIXED_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            payload = source.read(name)
            if name == "docProps/core.xml":
                payload = _fix_core_properties(payload)
            archive.writestr(info, payload)
    return output.getvalue()


def _new_workbook() -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = PRODUCER
    wb.properties.lastModifiedBy = PRODUCER
    wb.properties.created = FIXED_DOC_DATETIME
    wb.properties.modified = FIXED_DOC_DATETIME
    return wb


def build_workbook(dataset: Mapping[str, list[Mapping[str, Any]]]) -> Workbook:
    wb = _new_workbook()
    for sheet_name in SHEET_ORDER:
        ws = wb.create_sheet(title=sheet_name)
        _write_sheet(ws, sheet_name, list(dataset.get(sheet_name, [])))
    return wb


def workbook_bytes(dataset: Mapping[str, list[Mapping[str, Any]]]) -> bytes:
    buffer = BytesIO()
    build_workbook(dataset).save(buffer)
    return normalize_zip(buffer.getvalue())


def to_number(value: Any, kind: str) -> Any:
    """把取数结果归一成真正的数值。

    - `None` / `""` -> 0（数值列不留空，避免 SUM 得到 #N/A）
    - `bool` 不当 1/0 用，数值列极少见 bool，保险起见按 int 处理
    - `Decimal` -> float（本单数值只有计数/分钟数/百分比，无金额）
    - 数字字符串 -> int/float（例如上游 JSON 里存成 "12"）
    """

    if value is None or value == "":
        return 0 if kind == INT else 0.0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value) if kind == INT else float(value)
    if isinstance(value, Decimal):
        return int(value) if kind == INT else float(value)
    text = str(value).strip().replace(",", "")
    if kind == INT:
        return int(float(text))
    return float(text)


def to_cell_value(value: Any, kind: str) -> Any:
    if kind in (INT, FLOAT):
        return to_number(value, kind)
    if kind == BOOL:
        return BOOL_TEXT[bool(value)]
    if kind == DATETIME:
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        if isinstance(value, str) and value.strip():
            try:
                return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                return value
        return None
    return "" if value is None else str(value)


def _write_sheet(ws, sheet_name: str, rows: list[Mapping[str, Any]]) -> None:
    columns = SHEET_COLUMNS[sheet_name]
    for idx, column in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx, value=column.header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.border = CELL_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(idx)].width = column.width
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"

    for r, row in enumerate(rows, start=2):
        for c, column in enumerate(columns, start=1):
            cell = ws.cell(row=r, column=c, value=to_cell_value(row.get(column.key), column.kind))
            cell.border = CELL_BORDER
            if column.number_format:
                cell.number_format = column.number_format
        if sheet_name == "步骤明细":
            ws.row_dimensions[r].height = 16

    last_col = get_column_letter(len(columns))
    ws.auto_filter.ref = f"A1:{last_col}{max(len(rows) + 1, 1)}"


def write_workbook(dataset: Mapping[str, list[Mapping[str, Any]]], target: str | Path) -> Path:
    """把数据集写成 xlsx 文件，返回路径。"""

    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(workbook_bytes(dataset))
    return path


def render_xlsx(dataset: Mapping[str, list[Mapping[str, Any]]]) -> bytes:
    """内存渲染，供后台任务上传对象存储；与落盘版本逐字节同构（同一套写入逻辑）。"""

    return workbook_bytes(dataset)
