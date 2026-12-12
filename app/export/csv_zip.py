"""csv 渲染：4 个 csv 打成一个 zip。

- 文件名与 xlsx 工作表同名（概览.csv / 步骤明细.csv / 跳过原因分布.csv / 超时实例清单.csv）；
- 编码 utf-8-sig（Excel 直接双击打开不乱码），换行 \r\n；
- 表头与 xlsx 完全同源（`app.export.columns`），数值列写纯数字文本（可被 Excel 识别为数值）。
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping

from app.export.columns import BOOL, DATETIME, FLOAT, INT, SHEET_COLUMNS, SHEET_ORDER
from app.export.xlsx_writer import BOOL_TEXT

CSV_ENCODING = "utf-8-sig"
CSV_NEWLINE = "\r\n"


def _fmt(value: Any, kind: str) -> str:
    if kind in (INT, FLOAT):
        if value is None or value == "":
            return "0"
        if isinstance(value, Decimal):
            value = float(value)
        if isinstance(value, bool):
            value = int(value)
        if isinstance(value, str):
            value = value.strip().replace(",", "")
            value = float(value) if kind == FLOAT else int(float(value))
        return str(int(value)) if kind == INT else f"{float(value):.2f}"
    if kind == BOOL:
        return BOOL_TEXT[bool(value)]
    if kind == DATETIME:
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M")
        return "" if value is None else str(value)
    return "" if value is None else str(value)


def csv_bytes(sheet_name: str, rows: list[Mapping[str, Any]]) -> bytes:
    columns = SHEET_COLUMNS[sheet_name]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator=CSV_NEWLINE)
    writer.writerow([c.header for c in columns])
    for row in rows:
        writer.writerow([_fmt(row.get(c.key), c.kind) for c in columns])
    return buffer.getvalue().encode(CSV_ENCODING)


def render_csv_zip(dataset: Mapping[str, list[Mapping[str, Any]]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for sheet_name in SHEET_ORDER:
            info = zipfile.ZipInfo(f"{sheet_name}.csv", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, csv_bytes(sheet_name, list(dataset.get(sheet_name, []))))
    return buffer.getvalue()


def zip_entry_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.namelist()
