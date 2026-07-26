# -*- coding: utf-8 -*-
"""数据种子导出/导入 —— 让全新 clone  setup 后即拥有完整研究数据。

用法：
  .venv/bin/python scripts/seed_data.py export   # 把当前研究数据导出到 data/seed.json
  .venv/bin/python scripts/seed_data.py import   # 从 data/seed.json 导入（setup.sh 调用，幂等）

设计要点：
- 公司 id 在不同机器上不稳定，故 company_id 一律按 ticker 重映射。
- 产业追踪子系统（industries/chains/nodes/edges）自洽且全新库为空，保留显式 id 直接导入。
- 本地绝对路径清洗为文件名（避免指向他人机器路径）。
- 不种子化行情数据（current_facts/price_history 等由 fetch 脚本实时拉取）。
"""
import sys
import os
import json
import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from database.db import get_conn  # noqa: E402

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "seed.json"

# 需要种子化的"研究知识"表（不含可再生的行情/运行时数据）
SEED_TABLES = [
    "industries", "industry_profiles", "industry_chains", "chain_nodes",
    "chain_edges", "node_players", "theses", "reports", "catalysts", "valuations",
]
# 含 company_id 外键、需按 ticker 重映射的表
COMPANY_REF_TABLES = {"node_players", "theses", "reports", "catalysts", "valuations"}


def _sanitize_paths(rows):
    """绝对路径 → 文件名（避免指向导出机器的本地路径）。"""
    for d in rows:
        for k, v in list(d.items()):
            if isinstance(v, str) and v.startswith("/"):
                d[k] = os.path.basename(v)
    return rows


def export():
    conn = get_conn()
    id2ticker = {r["id"]: r["ticker"] for r in conn.execute("SELECT id, ticker FROM companies")}

    seed = {
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "companies": [],
        "tables": {},
    }
    # 公司（不含 id，导入端按 ticker 幂等插入后自行分配 id）
    for r in conn.execute("SELECT * FROM companies ORDER BY id"):
        d = dict(r)
        d.pop("id", None)
        seed["companies"].append(d)

    for t in SEED_TABLES:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
        if t in COMPANY_REF_TABLES:
            for d in rows:
                cid = d.get("company_id")
                d["_company_ticker"] = id2ticker.get(cid) if cid else None
        _sanitize_paths(rows)
        seed["tables"][t] = rows
    conn.close()

    SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEED_PATH.write_text(json.dumps(seed, ensure_ascii=False, indent=1), encoding="utf-8")
    summary = ", ".join(f"{t}:{len(seed['tables'][t])}" for t in SEED_TABLES)
    print(f"✓ 已导出到 {SEED_PATH}")
    print(f"  公司 {len(seed['companies'])} 家 | {summary}")


def import_seed():
    if not SEED_PATH.exists():
        print(f"⚠ 种子文件不存在：{SEED_PATH}（跳过）")
        return
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    conn = get_conn()

    # 1. 公司：按 ticker 幂等插入（不覆盖已有）
    for c in seed.get("companies", []):
        cols = list(c.keys())
        ph = ",".join("?" * len(cols))
        conn.execute(f"INSERT OR IGNORE INTO companies ({','.join(cols)}) VALUES ({ph})",
                     [c[k] for k in cols])
    conn.commit()
    # 2. 目标库 ticker → id 映射
    ticker2id = {r["ticker"]: r["id"] for r in conn.execute("SELECT id, ticker FROM companies")}

    # 3. 知识表：保留显式 id 幂等导入，company_id 按 ticker 重映射
    total = 0
    for t in SEED_TABLES:
        rows = seed["tables"].get(t, [])
        inserted = 0
        for d in rows:
            d = dict(d)
            ticker = d.pop("_company_ticker", None)
            if "company_id" in d:
                d["company_id"] = ticker2id.get(ticker) if ticker else None
            cols = list(d.keys())
            ph = ",".join("?" * len(cols))
            cur = conn.execute(f"INSERT OR IGNORE INTO {t} ({','.join(cols)}) VALUES ({ph})",
                               [d[k] for k in cols])
            inserted += cur.rowcount if cur.rowcount > 0 else 0
        conn.commit()
        total += inserted
        print(f"  {t}: 导入 {inserted}/{len(rows)} 行")
    conn.close()
    print(f"✓ 种子导入完成（新增 {total} 行，已存在的自动跳过）")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "import"
    if cmd == "export":
        export()
    elif cmd == "import":
        import_seed()
    else:
        print("用法：seed_data.py [export|import]")
