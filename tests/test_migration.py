"""Alembic：空库 upgrade head 建出四张业务表，downgrade base 能清干净。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
BUSINESS_TABLES = {"sop_templates", "sop_instances", "sop_instance_steps", "sop_export_jobs"}


def _config(db: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", "sqlite+pysqlite:///" + db.as_posix())
    return cfg


def _tables(db: Path) -> set[str]:
    with sqlite3.connect(db) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_migration_upgrade_creates_all_tables(tmp_path, monkeypatch):
    monkeypatch.delenv("SOP_EXPORT_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db = tmp_path / "migration.db"
    cfg = _config(db)

    command.upgrade(cfg, "head")

    with sqlite3.connect(db) as conn:
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert BUSINESS_TABLES <= _tables(db)
    assert version


def test_migration_downgrade_base_drops_business_tables(tmp_path, monkeypatch):
    monkeypatch.delenv("SOP_EXPORT_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db = tmp_path / "migration.db"
    cfg = _config(db)

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")

    remaining = _tables(db)
    assert not (BUSINESS_TABLES & remaining)