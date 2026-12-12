"""`Content-Disposition` 的 ASCII 回退名与 RFC 5987 编码。

缺陷复现口径：文件名里带双引号、CR/LF、分号时，回退名必须只剩
`[A-Za-z0-9._-]`，头部引号只能有包住回退名的那一对，CR/LF/分号不能
进入 fallback 段；真实名走 `quote(name, safe="")`，浏览器解码后仍是原名。
"""

from __future__ import annotations

import re
from urllib.parse import quote, unquote, urlparse

from app.api.exports import _content_disposition

BASE = "/api/sop-review/exports"
_FALLBACK_RE = re.compile(r'^attachment; filename="([^"]*)"; filename\*=UTF-8\'\'(.*)$')


def _parts(header: str) -> tuple[str, str]:
    match = _FALLBACK_RE.match(header)
    assert match is not None, header
    return match.group(1), match.group(2)


def test_evil_filename_cannot_break_out_of_header():
    evil = 'a"b\r\nc;d.xlsx'
    header = _content_disposition(evil)

    # 引号只能是包住回退名的那一对；CR/LF 不存在；分号只有两个参数分隔符。
    assert header.count('"') == 2, header
    assert "\r" not in header and "\n" not in header
    assert header.count(";") == 2, header
    assert header.endswith("filename*=UTF-8''" + quote(evil, safe=""))

    fallback, encoded = _parts(header)
    assert ";" not in fallback
    assert "\r" not in fallback and "\n" not in fallback
    assert unquote(encoded) == evil


def test_non_ascii_name_has_ascii_fallback_and_roundtrips():
    name = "复盘报告.xlsx"
    header = _content_disposition(name)
    fallback, encoded = _parts(header)

    assert re.fullmatch(r"[A-Za-z0-9._-]+", fallback), fallback
    assert unquote(encoded) == name
    assert encoded == quote(name, safe="")


def test_download_response_header_is_safe(client, headers, seeded, service):
    payload = {
        "template_id": "tpl-0001",
        "from": "2026-11-01T00:00:00",
        "to": "2026-11-30T23:59:59",
        "format": "xlsx",
    }
    accepted = client.post(BASE, json=payload, headers=headers)
    assert accepted.status_code == 202, accepted.text
    export_id = accepted.json()["export_id"]
    service.run(export_id)

    status = client.get(f"{BASE}/{export_id}", headers=headers).json()
    url = urlparse(status["download_url"])
    response = client.get(url.path + ("?" + url.query if url.query else ""))
    assert response.status_code == 200

    header = response.headers["content-disposition"]
    assert header.count('"') == 2, header
    assert "\r" not in header and "\n" not in header
    assert header.count(";") == 2, header
    assert "filename*=UTF-8''" in header

    fallback, encoded = _parts(header)
    assert re.fullmatch(r"[A-Za-z0-9._-]+", fallback), fallback
    assert unquote(encoded) == status["file_name"]


def test_fallback_is_ascii_safe_for_all_shapes_and_empty_name():
    for name in ['a"b\r\nc;d.xlsx', "复盘报告.xlsx", "", "..", "a b/c"]:
        header = _content_disposition(name)
        fallback, _ = _parts(header)
        assert re.fullmatch(r"[A-Za-z0-9._-]+", fallback), (name, fallback)

    assert _parts(_content_disposition(""))[0] == "download"
