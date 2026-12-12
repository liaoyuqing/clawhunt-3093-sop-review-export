"""CSV 格式：4 个文件打成一个 zip，表头与 xlsx 同源。"""

from __future__ import annotations

import csv
import io
import re
import zipfile

import pytest

from app.export.columns import SHEET_COLUMNS, SHEET_ORDER
from app.export.csv_zip import render_csv_zip
from app.export.queries import ExportQuery, build_dataset
from app.seed import ORG_ID, SAMPLE_DATE_FROM, SAMPLE_DATE_TO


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


def _open_zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(data))


def test_zip_contains_exactly_four_csv_files(dataset):
    data = render_csv_zip(dataset)
    with _open_zip(data) as archive:
        names = archive.namelist()
    assert names == [f"{sheet}.csv" for sheet in SHEET_ORDER]
    assert len(names) == 4


def test_csv_headers_match_xlsx_spec(dataset):
    data = render_csv_zip(dataset)
    with _open_zip(data) as archive:
        for sheet in SHEET_ORDER:
            raw = archive.read(f"{sheet}.csv")
            assert raw.startswith(b"\xef\xbb\xbf"), "CSV 必须是 utf-8-sig（Excel 双击不乱码）"
            text = raw.decode("utf-8-sig")
            reader = csv.reader(io.StringIO(text))
            header = next(reader)
            assert header == [c.header for c in SHEET_COLUMNS[sheet]]


def test_csv_rows_and_numeric_values(dataset):
    data = render_csv_zip(dataset)
    with _open_zip(data) as archive:
        text = archive.read("步骤明细.csv").decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == len(dataset["步骤明细"]) == 54
    durations = [float(r["耗时(分钟)"]) for r in rows]
    assert sum(durations) == 469
    assert all(re.fullmatch(r"\d+", r["耗时(分钟)"]) for r in rows), "数值列应为纯数字文本"

    with _open_zip(data) as archive:
        timeout_text = archive.read("超时实例清单.csv").decode("utf-8-sig")
    timeout_rows = list(csv.DictReader(io.StringIO(timeout_text)))
    assert sum(float(r["超时分钟数"]) for r in timeout_rows) == 90


def test_empty_dataset_still_has_headers():
    empty = {sheet: [] for sheet in SHEET_ORDER}
    data = render_csv_zip(empty)
    with _open_zip(data) as archive:
        text = archive.read("概览.csv").decode("utf-8-sig")
    header = next(csv.reader(io.StringIO(text)))
    assert header == [c.header for c in SHEET_COLUMNS["概览"]]
