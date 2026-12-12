"""四张表的列定义（白名单）。

这是 AC1 / AC4 的唯一事实来源：
- 中文列名在这里集中定义，xlsx 与 csv(zip) 共用同一份，保证两份文件表头一致；
- 只有这里列出的列会被写出。任何敏感字段（手机号、证件号……）都不在表中，
  因此 `SELECT *` 式的实现无法通过 `tests/test_ac4_no_pii.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

SHEET_OVERVIEW = "概览"
SHEET_STEPS = "步骤明细"
SHEET_SKIP = "跳过原因分布"
SHEET_TIMEOUT = "超时实例清单"

SHEET_ORDER: tuple[str, ...] = (SHEET_OVERVIEW, SHEET_STEPS, SHEET_SKIP, SHEET_TIMEOUT)

TEXT = "text"
INT = "int"
FLOAT = "float"
DATETIME = "datetime"
BOOL = "bool"

NUMERIC_KINDS = (INT, FLOAT)


@dataclass(frozen=True)
class ColumnSpec:
    key: str
    header: str
    kind: str = TEXT
    width: int = 16
    number_format: str | None = None

    @property
    def is_numeric(self) -> bool:
        return self.kind in NUMERIC_KINDS


def _int(key: str, header: str, width: int = 14) -> ColumnSpec:
    return ColumnSpec(key, header, INT, width, "#,##0")


def _float(key: str, header: str, width: int = 16) -> ColumnSpec:
    return ColumnSpec(key, header, FLOAT, width, "#,##0.00")


OVERVIEW_COLUMNS: tuple[ColumnSpec, ...] = (
    ColumnSpec("template_code", "模板编号", TEXT, 18),
    ColumnSpec("template_name", "模板名称", TEXT, 30),
    ColumnSpec("version_no", "版本号", TEXT, 10),
    _int("instance_total", "实例总数"),
    _int("instance_done", "完成实例数"),
    _int("instance_timeout", "超时实例数"),
    _int("step_skipped", "跳过步骤数"),
    _float("avg_duration_minutes", "平均完成时长(分钟)"),
    _float("timeout_rate_pct", "超时率(%)"),
)

STEP_COLUMNS: tuple[ColumnSpec, ...] = (
    ColumnSpec("instance_id", "实例ID", TEXT, 38),
    ColumnSpec("template_code", "模板编号", TEXT, 18),
    ColumnSpec("template_name", "模板名称", TEXT, 28),
    _int("seq", "步骤序号", 12),
    ColumnSpec("step_name", "步骤名称", TEXT, 26),
    ColumnSpec("owner_role", "负责人角色", TEXT, 16),
    ColumnSpec("status", "状态", TEXT, 12),
    ColumnSpec("started_at", "开始时间", DATETIME, 18, "yyyy-mm-dd hh:mm"),
    ColumnSpec("finished_at", "结束时间", DATETIME, 18, "yyyy-mm-dd hh:mm"),
    _int("duration_minutes", "耗时(分钟)", 14),
    ColumnSpec("is_timeout", "是否超时", BOOL, 12),
    ColumnSpec("is_skipped", "是否跳过", BOOL, 12),
)

SKIP_COLUMNS: tuple[ColumnSpec, ...] = (
    ColumnSpec("skip_reason", "跳过原因", TEXT, 32),
    _int("occurrences", "次数", 12),
    _float("share_pct", "占比(%)", 12),
    _int("instance_count", "涉及实例数", 14),
)

TIMEOUT_COLUMNS: tuple[ColumnSpec, ...] = (
    ColumnSpec("instance_id", "实例ID", TEXT, 38),
    ColumnSpec("site_name", "会所", TEXT, 22),
    ColumnSpec("owner_role", "负责人角色", TEXT, 16),
    ColumnSpec("step_name", "超时步骤", TEXT, 26),
    _int("timeout_minutes", "超时分钟数", 14),
)

SHEET_COLUMNS: dict[str, tuple[ColumnSpec, ...]] = {
    SHEET_OVERVIEW: OVERVIEW_COLUMNS,
    SHEET_STEPS: STEP_COLUMNS,
    SHEET_SKIP: SKIP_COLUMNS,
    SHEET_TIMEOUT: TIMEOUT_COLUMNS,
}

#: 出现即视为导出泄漏的敏感字段词（AC4 用表头断言）
FORBIDDEN_HEADER_TERMS: tuple[str, ...] = (
    "手机",
    "电话",
    "手机号",
    "证件",
    "证件号",
    "身份证",
    "护照",
    "邮箱",
    "微信",
    "姓名",
    "住址",
    "地址",
    "银行卡",
)

#: 单元格取值扫描用的 PII 形态（防止把敏感值塞进备注等自由文本列）
PII_VALUE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("mobile", r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    ("id_card", r"(?<!\d)\d{17}[\dXx](?!\d)"),
    ("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


def headers(sheet: str) -> list[str]:
    return [c.header for c in SHEET_COLUMNS[sheet]]


def numeric_headers(sheet: str) -> list[str]:
    return [c.header for c in SHEET_COLUMNS[sheet] if c.is_numeric]


def all_headers() -> Iterable[str]:
    for sheet in SHEET_ORDER:
        yield from headers(sheet)
