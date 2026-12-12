"""按 format 分派渲染，产出 (bytes, 文件名, Content-Type)。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from app.export.columns import SHEET_ORDER
from app.export.csv_zip import render_csv_zip
from app.export.queries import total_rows
from app.export.xlsx_writer import render_xlsx

FORMAT_XLSX = "xlsx"
FORMAT_CSV = "csv"
SUPPORTED_FORMATS = (FORMAT_XLSX, FORMAT_CSV)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_ZIP_MIME = "application/zip"


@dataclass(frozen=True)
class RenderedExport:
    data: bytes
    file_name: str
    content_type: str
    rows: int

    @property
    def size_bytes(self) -> int:
        return len(self.data)


def render(export_format: str, dataset: Mapping[str, list[Mapping[str, Any]]], export_id: str) -> RenderedExport:
    if export_format == FORMAT_XLSX:
        stem = f"sop-review-{export_id}.xlsx"
        return RenderedExport(render_xlsx(dataset), stem, XLSX_MIME, total_rows(dataset))
    if export_format == FORMAT_CSV:
        stem = f"sop-review-{export_id}.zip"
        return RenderedExport(render_csv_zip(dataset), stem, CSV_ZIP_MIME, total_rows(dataset))
    raise ValueError(f"不支持的导出格式：{export_format}")


__all__ = [
    "CSV_ZIP_MIME",
    "FORMAT_CSV",
    "FORMAT_XLSX",
    "RenderedExport",
    "SHEET_ORDER",
    "SUPPORTED_FORMATS",
    "XLSX_MIME",
    "render",
]
