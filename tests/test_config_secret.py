"""签名密钥只能来自环境变量：缺失、过短都必须启动失败，显式配置必须生效。"""

from __future__ import annotations

import pytest

from app.config import load_settings


def test_signing_secret_is_required():
    with pytest.raises(RuntimeError, match="SOP_EXPORT_SIGNING_SECRET"):
        load_settings({})


def test_signing_secret_must_be_at_least_32_chars():
    with pytest.raises(RuntimeError, match="SOP_EXPORT_SIGNING_SECRET"):
        load_settings({"SOP_EXPORT_SIGNING_SECRET": "x" * 31})


def test_explicit_signing_secret_is_used():
    secret = "y" * 40
    settings = load_settings({"SOP_EXPORT_SIGNING_SECRET": secret})
    assert settings.signing_secret == secret
