# -*- coding: utf-8 -*-
"""数据库连接与初始化助手。统一事实表的数据访问入口。"""
import sqlite3
from pathlib import Path

# 数据库文件位置：项目根目录/data/analysis.db
DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "analysis.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_conn(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """获取数据库连接（行工厂返回 dict-like 行）。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrate(db_path: Path = DB_PATH) -> None:
    """对已有数据库做轻量迁移：补齐 reports 表新增列（幂等）。"""
    conn = get_conn(db_path)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(reports)")}
        additions = [
            ("review_status", "TEXT DEFAULT 'approved'"),
            ("result_path", "TEXT"),
            ("job_id", "TEXT"),
            ("task_type", "TEXT"),
        ]
        for name, typ in additions:
            if name not in cols:
                conn.execute(f"ALTER TABLE reports ADD COLUMN {name} {typ}")
        # meetings 表：决议审阅状态（反馈5.8 先看再回灌）
        mcols = {r["name"] for r in conn.execute("PRAGMA table_info(meetings)")}
        if "decision_status" not in mcols:
            conn.execute("ALTER TABLE meetings ADD COLUMN decision_status TEXT")
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """执行 schema.sql 初始化数据库（幂等）。"""
    conn = get_conn(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()
    migrate(db_path)


if __name__ == "__main__":
    init_db()
    conn = get_conn()
    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"数据库已初始化：{DB_PATH}")
    print(f"表：{', '.join(tables)}")
    conn.close()
