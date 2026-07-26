# -*- coding: utf-8 -*-
"""产业追踪与传导 · Phase 1：产业管理 + 导入管道 + 链条地图。

核心流程：
  选产业 → 导入报告/深度分析 → LLM 结构化提取 → 用户确认 → 入库（链条地图）
"""
import json
import datetime
from pathlib import Path

from database.db import get_conn
from services import llm_client

# ────────────────────────────────────────────────────────────
# 一、产业 CRUD
# ────────────────────────────────────────────────────────────

def add_industry(name: str, scope: str = "") -> dict:
    """添加一个追踪产业。返回 {id, name}。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO industries (name, scope) VALUES (?, ?)",
            (name, scope))
        conn.commit()
        row = conn.execute("SELECT id, name, scope FROM industries WHERE name=?", (name,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def list_industries(status: str = "active") -> list[dict]:
    """列出追踪产业。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM industries WHERE status=? ORDER BY id", (status,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def archive_industry(industry_id: int):
    """归档产业（不再追踪）。"""
    conn = get_conn()
    try:
        conn.execute("UPDATE industries SET status='archived', updated_at=datetime('now','localtime') WHERE id=?",
                     (industry_id,))
        conn.commit()
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 二、导入管道：文件 → 文本 → LLM 提取 → 结构化 JSON
# ────────────────────────────────────────────────────────────

# LLM 提取的目标 schema（给 LLM 看的）
EXTRACT_SCHEMA_HINT = """{
  "industry": "产业名称",
  "scope": "覆盖范围",
  "analyzed_at": "YYYY-MM-DD",
  "sentiment": "扩张/复苏/筑底/收缩",
  "cycle_position": "周期位置（一句话）",
  "thesis": "一句话核心论点",
  "falsifiable": ["可证伪条件1", "可证伪条件2"],
  "key_indicators": [{"name": "指标名", "type": "领先/同步/滞后", "current": "当前值"}],
  "chains": [
    {
      "chain_name": "子链名称（如AI算力链）",
      "description": "这条链的核心逻辑（一句话）",
      "is_primary": true,
      "nodes": [
        {"name": "节点名", "layer": "上游/中游/下游/终端", "order": 1}
      ],
      "edges": [
        {"from": "节点A", "to": "节点B", "mechanism": "产能约束/价格传导/订单拉动/技术依赖/政策管制", "lag": "时滞", "strength": "强/中/弱", "note": "补充"}
      ],
      "players": [
        {"node": "节点名", "name": "公司名", "ticker": "代码", "share": "市占率", "note": "角色说明"}
      ]
    }
  ],
  "report_markdown": "（如果原文是完整报告则放全文，否则留空）"
}"""


def extract_text_from_file(file_path: str) -> str:
    """从 DOCX/PDF/MD 文件提取纯文本。"""
    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix == ".docx":
        from docx import Document
        doc = Document(str(path))
        parts = []
        for p in doc.paragraphs:
            if p.text.strip():
                # 标题加 # 前缀，保留结构
                if p.style and p.style.name.startswith("Heading"):
                    level = p.style.name.replace("Heading ", "").replace("Heading", "1")
                    try:
                        level = int(level)
                    except ValueError:
                        level = 1
                    parts.append("#" * level + " " + p.text.strip())
                else:
                    parts.append(p.text.strip())
        # 也提取表格
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                parts.append(" | ".join(cells))
        return "\n".join(parts)

    elif suffix == ".md":
        return path.read_text(encoding="utf-8")

    elif suffix == ".pdf":
        # 尝试 markitdown，兜底 PyPDF2
        try:
            from markitdown import MarkItDown
            md = MarkItDown()
            result = md.convert(str(path))
            return result.text_content
        except ImportError:
            pass
        try:
            from PyPDF2 import PdfReader
            reader = PdfReader(str(path))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except ImportError:
            raise RuntimeError("PDF 解析需要 markitdown 或 PyPDF2，请安装：pip install markitdown")

    else:
        raise ValueError(f"不支持的文件格式：{suffix}（支持 .docx / .md / .pdf）")


def extract_industry_structure(text: str, file_name: str = "") -> dict:
    """用 LLM 从报告文本中提取结构化产业档案。返回符合 EXTRACT_SCHEMA_HINT 的 dict。

    长文本（>12000字）自动分段提取再合并，避免后半段信息丢失。
    """
    MAX_CHUNK = 12000
    if len(text) <= MAX_CHUNK:
        return _extract_single(text, file_name)
    # 分段提取：取前段（全景+链条）+ 中段（竞争格局）+ 尾段（风险+催化剂）
    chunks = [text[:MAX_CHUNK]]
    mid_start = len(text) // 3
    chunks.append(text[mid_start:mid_start + MAX_CHUNK])
    if len(text) > MAX_CHUNK * 2:
        chunks.append(text[-MAX_CHUNK:])
    # 对每段提取，合并结果（以第一段为主，后续段补充 chains/players）
    primary = _extract_single(chunks[0], file_name)
    for chunk in chunks[1:]:
        try:
            supplementary = _extract_single(chunk, file_name)
            # 补充链条（如果主段没有的链）
            existing_chains = {c.get("chain_name") for c in primary.get("chains", [])}
            for ch in supplementary.get("chains", []):
                if ch.get("chain_name") not in existing_chains:
                    primary.setdefault("chains", []).append(ch)
            # 补充可证伪条件
            primary.setdefault("falsifiable", []).extend(
                f for f in supplementary.get("falsifiable", []) if f not in primary.get("falsifiable", []))
        except Exception:
            continue
    return primary


def _extract_single(text: str, file_name: str = "") -> dict:
    """单段文本的 LLM 结构化提取。"""
    truncated = text[:12000]
    prompt = f"""你是产业研究分析师。请从以下产业报告中提取结构化的产业链信息。

【文件】{file_name}
【报告内容】
{truncated}

【提取要求】
1. 识别产业名称、覆盖范围、景气状态、周期位置、核心论点
2. 提取产业链结构：识别主要子链（如AI算力链、手机链等），每条链 5-8 个节点
3. 节点之间的连接关系：传导机制、时滞、强度
4. 每个节点上的关键玩家（公司名+代码+市占率）
5. 关键产业指标（领先/同步/滞后）
6. 可证伪条件

【输出格式】严格按以下 JSON 结构输出：
{EXTRACT_SCHEMA_HINT}

【注意】
- 节点粒度：不要太细（如"EUV光源"），也不要太粗（如"半导体"），以"能区分传导路径"为准
- 每条链 5-8 个节点为宜
- ticker 尽量给准确（美股用 NVDA/TSM/ASML，港股用 0700.HK，韩股用 000660.KS）
- report_markdown 字段留空字符串（原文另行存储）
- 只输出 JSON，不要任何额外文字"""

    result = llm_client.chat_json(
        prompt, tier="extract", temperature=0.2, max_tokens=6000, timeout=300)
    return result


def import_industry_report(file_path: str, auto_confirm: bool = False) -> dict:
    """完整导入流程：文件 → 文本 → LLM 提取 → (确认) → 入库。

    auto_confirm=True 时跳过确认直接入库（用于测试/脚本）。
    返回 {"extracted": dict, "saved": bool, "industry_id": int|None}
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{file_path}")

    # 1. 提取文本
    text = extract_text_from_file(str(path))
    if len(text.strip()) < 200:
        raise ValueError(f"文件内容过短（{len(text)}字），可能提取失败：{file_path}")

    # 2. LLM 结构化提取
    extracted = extract_industry_structure(text, file_name=path.name)

    # 3. 入库（auto_confirm 或用户确认后）
    if auto_confirm:
        industry_id = save_industry_profile(extracted, source_path=str(path))
        return {"extracted": extracted, "saved": True, "industry_id": industry_id}
    else:
        return {"extracted": extracted, "saved": False, "industry_id": None}


# ────────────────────────────────────────────────────────────
# 三、入库：结构化 JSON → 数据库
# ────────────────────────────────────────────────────────────

def save_industry_profile(data: dict, source_path: str = "") -> int:
    """把提取的结构化产业档案写入数据库。返回 industry_id。

    流程：industries → industry_profiles → chains → nodes → edges → players
    自动关联：node_players 中 ticker 匹配 companies 表的填 company_id。
    """
    conn = get_conn()
    try:
        industry_name = data.get("industry", "未命名产业")
        scope = data.get("scope", "")

        # 1. 产业主表（存在则复用）
        conn.execute("INSERT OR IGNORE INTO industries (name, scope) VALUES (?, ?)",
                     (industry_name, scope))
        ind_row = conn.execute("SELECT id FROM industries WHERE name=?", (industry_name,)).fetchone()
        industry_id = ind_row["id"]
        # 更新 scope（如果新的更详细）
        if scope:
            conn.execute("UPDATE industries SET scope=?, updated_at=datetime('now','localtime') WHERE id=?",
                         (scope, industry_id))

        # 2. 产业档案
        conn.execute("""INSERT INTO industry_profiles
            (industry_id, mode, source_path, analyzed_at, sentiment, cycle_position,
             thesis, falsifiable, key_indicators, report_markdown)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (industry_id, "import", source_path,
             data.get("analyzed_at", datetime.datetime.now().strftime("%Y-%m-%d")),
             data.get("sentiment", ""), data.get("cycle_position", ""),
             data.get("thesis", ""),
             json.dumps(data.get("falsifiable", []), ensure_ascii=False),
             json.dumps(data.get("key_indicators", []), ensure_ascii=False),
             data.get("report_markdown", "")))

        # 3. 链条 + 节点 + 连接 + 玩家
        for chain_data in data.get("chains", []):
            chain_name = chain_data.get("chain_name", "主链")
            conn.execute("""INSERT OR IGNORE INTO industry_chains
                (industry_id, chain_name, description, is_primary)
                VALUES (?,?,?,?)""",
                (industry_id, chain_name, chain_data.get("description", ""),
                 1 if chain_data.get("is_primary") else 0))
            chain_row = conn.execute(
                "SELECT id FROM industry_chains WHERE industry_id=? AND chain_name=?",
                (industry_id, chain_name)).fetchone()
            chain_id = chain_row["id"]

            # 节点
            node_id_map = {}  # node_name → node_id
            for node in chain_data.get("nodes", []):
                conn.execute("""INSERT OR IGNORE INTO chain_nodes
                    (chain_id, node_name, layer, node_order, description)
                    VALUES (?,?,?,?,?)""",
                    (chain_id, node["name"], node.get("layer", ""),
                     node.get("order", 0), node.get("description", "")))
                nrow = conn.execute(
                    "SELECT id FROM chain_nodes WHERE chain_id=? AND node_name=?",
                    (chain_id, node["name"])).fetchone()
                node_id_map[node["name"]] = nrow["id"]

            # 连接
            for edge in chain_data.get("edges", []):
                from_id = node_id_map.get(edge.get("from"))
                to_id = node_id_map.get(edge.get("to"))
                if from_id and to_id:
                    conn.execute("""INSERT OR IGNORE INTO chain_edges
                        (chain_id, from_node_id, to_node_id, mechanism, normal_lag, strength, note)
                        VALUES (?,?,?,?,?,?,?)""",
                        (chain_id, from_id, to_id,
                         edge.get("mechanism", ""), edge.get("lag", ""),
                         edge.get("strength", ""), edge.get("note", "")))

            # 玩家
            for player in chain_data.get("players", []):
                node_name = player.get("node", "")
                node_id = node_id_map.get(node_name)
                if not node_id:
                    continue
                ticker = player.get("ticker", "")
                # 尝试关联 companies 表
                company_id = None
                if ticker:
                    co = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
                    if co:
                        company_id = co["id"]
                conn.execute("""INSERT OR IGNORE INTO node_players
                    (node_id, company_id, company_name, ticker, market_share, role_note)
                    VALUES (?,?,?,?,?,?)""",
                    (node_id, company_id, player.get("name", ""),
                     ticker, player.get("share", ""), player.get("note", "")))

        conn.commit()
        return industry_id
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 四、查询：读取产业链条地图
# ────────────────────────────────────────────────────────────

def get_industry_map(industry_id: int) -> dict:
    """读取产业的完整链条地图。返回结构化 dict。"""
    conn = get_conn()
    try:
        ind = conn.execute("SELECT * FROM industries WHERE id=?", (industry_id,)).fetchone()
        if not ind:
            raise ValueError(f"产业不存在：id={industry_id}")

        # 最新档案
        profile = conn.execute(
            "SELECT * FROM industry_profiles WHERE industry_id=? ORDER BY id DESC LIMIT 1",
            (industry_id,)).fetchone()

        # 所有链条
        chains = conn.execute(
            "SELECT * FROM industry_chains WHERE industry_id=? ORDER BY is_primary DESC, id",
            (industry_id,)).fetchall()

        result = {
            "industry": dict(ind),
            "profile": dict(profile) if profile else None,
            "chains": []
        }

        for chain in chains:
            chain_dict = dict(chain)
            # 节点
            nodes = conn.execute(
                "SELECT * FROM chain_nodes WHERE chain_id=? ORDER BY node_order",
                (chain["id"],)).fetchall()
            chain_dict["nodes"] = [dict(n) for n in nodes]

            # 连接（带节点名）
            edges = conn.execute("""
                SELECT e.*, fn.node_name as from_name, tn.node_name as to_name
                FROM chain_edges e
                JOIN chain_nodes fn ON e.from_node_id = fn.id
                JOIN chain_nodes tn ON e.to_node_id = tn.id
                WHERE e.chain_id=?""", (chain["id"],)).fetchall()
            chain_dict["edges"] = [dict(e) for e in edges]

            # 玩家
            players = conn.execute("""
                SELECT p.*, n.node_name
                FROM node_players p
                JOIN chain_nodes n ON p.node_id = n.id
                WHERE p.node_id IN (SELECT id FROM chain_nodes WHERE chain_id=?)""",
                (chain["id"],)).fetchall()
            chain_dict["players"] = [dict(p) for p in players]

            result["chains"].append(chain_dict)

        return result
    finally:
        conn.close()


def get_company_industry_context(company_id: int) -> list[dict]:
    """查询某家公司在产业链中的位置（通过 node_players 关联）。"""
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT p.*, n.node_name, n.layer, c.chain_name, c.industry_id,
                   i.name as industry_name
            FROM node_players p
            JOIN chain_nodes n ON p.node_id = n.id
            JOIN industry_chains c ON n.chain_id = c.id
            JOIN industries i ON c.industry_id = i.id
            WHERE p.company_id = ?""", (company_id,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 4.5、传导记录过期清理
# ────────────────────────────────────────────────────────────

def expire_stale_transmissions(max_age_days=14):
    """将超过 max_age_days 天仍为 predicted/confirming 的传导记录自动标记为 faded。

    晨报生成时自动调用，防止旧事件永远挂着 active。
    返回 {"events_faded": int, "transmissions_faded": int}
    """
    import datetime as _dt
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=max_age_days)).strftime("%Y-%m-%d")
    conn = get_conn()
    try:
        # 过期传导记录
        note = f'超过{max_age_days}天自动衰减'
        stale_t = conn.execute("""UPDATE transmission_records
            SET status='faded', resolved_at=datetime('now','localtime'),
                resolution_note=?
            WHERE status IN ('predicted','confirming') AND predicted_at < ?""",
            (note, cutoff))
        transmissions_faded = stale_t.rowcount
        # 过期事件（所有传导都 faded/resolved 的事件也标记 resolved）
        stale_e = conn.execute("""UPDATE transmission_events
            SET status='resolved'
            WHERE status IN ('active','monitoring') AND event_date < ?
              AND id NOT IN (SELECT DISTINCT event_id FROM transmission_records WHERE status IN ('predicted','confirming'))""",
            (cutoff,))
        events_faded = stale_e.rowcount
        conn.commit()
        return {"events_faded": events_faded, "transmissions_faded": transmissions_faded}
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 五、CLI 入口（手动测试用）
# ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("用法：python -m services.industry_tracking <命令> [参数]")
        print("命令：")
        print("  list                    列出追踪产业")
        print("  add <名称> [范围]       添加产业")
        print("  import <文件路径>       导入产业报告")
        print("  map <产业ID>            查看链条地图")
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == "list":
        for ind in list_industries():
            print(f"  [{ind['id']}] {ind['name']} — {ind.get('scope', '')}")

    elif cmd == "add":
        name = sys.argv[2] if len(sys.argv) > 2 else input("产业名称：")
        scope = sys.argv[3] if len(sys.argv) > 3 else ""
        result = add_industry(name, scope)
        print(f"  ✓ 已添加：{result}")

    elif cmd == "import":
        fpath = sys.argv[2] if len(sys.argv) > 2 else input("文件路径：")
        print(f"  正在导入：{fpath}")
        print(f"  提取文本...")
        result = import_industry_report(fpath, auto_confirm=True)
        if result["saved"]:
            print(f"  ✓ 已入库，industry_id={result['industry_id']}")
            # 打印摘要
            ext = result["extracted"]
            print(f"  产业：{ext.get('industry')}")
            print(f"  景气：{ext.get('sentiment')} | 周期：{ext.get('cycle_position', '')[:40]}")
            print(f"  链条数：{len(ext.get('chains', []))}")
            for ch in ext.get("chains", []):
                print(f"    - {ch['chain_name']}：{len(ch.get('nodes',[]))} 节点, "
                      f"{len(ch.get('edges',[]))} 连接, {len(ch.get('players',[]))} 玩家")
        else:
            print("  提取完成（未入库），请确认后调用 save_industry_profile()")
            print(json.dumps(result["extracted"], ensure_ascii=False, indent=2)[:2000])

    elif cmd == "map":
        iid = int(sys.argv[2]) if len(sys.argv) > 2 else int(input("产业ID："))
        m = get_industry_map(iid)
        print(f"\n{'='*60}")
        print(f"产业：{m['industry']['name']}")
        print(f"范围：{m['industry'].get('scope', '')}")
        if m["profile"]:
            p = m["profile"]
            print(f"景气：{p.get('sentiment', '')} | 周期：{p.get('cycle_position', '')}")
            print(f"论点：{p.get('thesis', '')}")
        print(f"{'='*60}")
        for ch in m["chains"]:
            primary = " ★主链" if ch.get("is_primary") else ""
            print(f"\n  【{ch['chain_name']}】{primary}")
            print(f"   {ch.get('description', '')}")
            print(f"   节点：{' → '.join(n['node_name'] for n in ch['nodes'])}")
            print(f"   连接：")
            for e in ch["edges"]:
                print(f"     {e['from_name']} → {e['to_name']} "
                      f"[{e.get('mechanism','')}/{e.get('strength','')}/{e.get('normal_lag','')}]")
            print(f"   玩家：")
            for p in ch["players"]:
                linked = " ←已关联" if p.get("company_id") else ""
                print(f"     {p['node_name']}: {p['company_name']} ({p.get('ticker','')}) "
                      f"{p.get('market_share','')}{linked}")


# ────────────────────────────────────────────────────────────
# 六、扰动事件管理（Phase 3）
# ────────────────────────────────────────────────────────────

def add_event(industry_id: int, title: str, node_id: int = None,
              description: str = "", source: str = "手动",
              event_date: str = None) -> dict:
    """添加一个扰动事件。返回 {id, title, status}。"""
    import datetime as _dt
    conn = get_conn()
    try:
        cur = conn.execute("""INSERT INTO transmission_events
            (industry_id, node_id, event_date, title, description, source)
            VALUES (?,?,?,?,?,?)""",
            (industry_id, node_id,
             event_date or _dt.datetime.now().strftime("%Y-%m-%d"),
             title, description, source))
        conn.commit()
        row = conn.execute("SELECT * FROM transmission_events WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def list_events(industry_id: int = None, status: str = None) -> list[dict]:
    """列出扰动事件。可按产业和状态过滤。"""
    conn = get_conn()
    try:
        sql = """SELECT e.*, n.node_name, i.name as industry_name
                 FROM transmission_events e
                 LEFT JOIN chain_nodes n ON e.node_id = n.id
                 JOIN industries i ON e.industry_id = i.id WHERE 1=1"""
        params = []
        if industry_id:
            sql += " AND e.industry_id=?"
            params.append(industry_id)
        if status:
            sql += " AND e.status=?"
            params.append(status)
        sql += " ORDER BY e.event_date DESC, e.id DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_event_status(event_id: int, status: str):
    """更新事件状态：active/monitoring/resolved/noise。"""
    conn = get_conn()
    try:
        conn.execute("UPDATE transmission_events SET status=? WHERE id=?",
                     (status, event_id))
        conn.commit()
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 七、传导记录（Phase 3）
# ────────────────────────────────────────────────────────────

def add_transmission(event_id: int, chain_id: int, target_company_id: int = None,
                     target_node_id: int = None, path_nodes: list = None,
                     direction: str = "", strength: str = "", lag: str = "",
                     mechanism: str = "", hedge: str = "",
                     action_hint: str = "") -> dict:
    """添加一条传导记录。"""
    conn = get_conn()
    try:
        cur = conn.execute("""INSERT INTO transmission_records
            (event_id, chain_id, path_nodes, target_company_id, target_node_id,
             direction, strength, lag, mechanism, hedge, action_hint)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, chain_id,
             json.dumps(path_nodes or [], ensure_ascii=False),
             target_company_id, target_node_id,
             direction, strength, lag, mechanism, hedge, action_hint))
        conn.commit()
        row = conn.execute("SELECT * FROM transmission_records WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def list_transmissions(event_id: int = None, company_id: int = None,
                       status: str = None) -> list[dict]:
    """查询传导记录。可按事件、公司、状态过滤。"""
    conn = get_conn()
    try:
        sql = """SELECT t.*, e.title as event_title, e.event_date,
                        c.name as company_name, c.ticker,
                        n.node_name as target_node_name,
                        ch.chain_name
                 FROM transmission_records t
                 JOIN transmission_events e ON t.event_id = e.id
                 LEFT JOIN companies c ON t.target_company_id = c.id
                 LEFT JOIN chain_nodes n ON t.target_node_id = n.id
                 JOIN industry_chains ch ON t.chain_id = ch.id
                 WHERE 1=1"""
        params = []
        if event_id:
            sql += " AND t.event_id=?"
            params.append(event_id)
        if company_id:
            sql += " AND t.target_company_id=?"
            params.append(company_id)
        if status:
            sql += " AND t.status=?"
            params.append(status)
        sql += " ORDER BY t.predicted_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def update_transmission_status(record_id: int, status: str, note: str = ""):
    """更新传导记录状态：predicted/confirming/confirmed/faded/falsified。"""
    import datetime as _dt
    conn = get_conn()
    try:
        resolved = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status in ("confirmed", "faded", "falsified") else None
        conn.execute("""UPDATE transmission_records
            SET status=?, resolved_at=COALESCE(?, resolved_at), resolution_note=?
            WHERE id=?""", (status, resolved, note, record_id))
        conn.commit()
    finally:
        conn.close()


def get_company_transmissions(company_id: int, active_only: bool = True) -> list[dict]:
    """查询某公司当前面临的所有传导信号（用于晨报/会议上下文）。"""
    statuses = "('predicted','confirming')" if active_only else None
    conn = get_conn()
    try:
        sql = """SELECT t.*, e.title as event_title, e.event_date, e.source as event_source,
                        n.node_name as target_node_name, ch.chain_name,
                        i.name as industry_name
                 FROM transmission_records t
                 JOIN transmission_events e ON t.event_id = e.id
                 JOIN industry_chains ch ON t.chain_id = ch.id
                 JOIN industries i ON ch.industry_id = i.id
                 LEFT JOIN chain_nodes n ON t.target_node_id = n.id
                 WHERE t.target_company_id=?"""
        params = [company_id]
        if active_only:
            sql += " AND t.status IN ('predicted','confirming')"
        sql += " ORDER BY e.event_date DESC"
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ────────────────────────────────────────────────────────────
# 八、LLM 传导推理（Phase 3：事件 → 沿链条推理 → 生成传导记录）
# ────────────────────────────────────────────────────────────

def analyze_transmission(event_id: int) -> list[dict]:
    """对一个扰动事件，用 LLM 沿链条推理传导影响，生成传导记录并入库。

    流程：读取事件 + 链条地图 → LLM 推理 → 结构化传导记录 → 入库
    返回生成的传导记录列表。
    """
    conn = get_conn()
    try:
        event = conn.execute("SELECT * FROM transmission_events WHERE id=?", (event_id,)).fetchone()
        if not event:
            raise ValueError(f"事件不存在：id={event_id}")
        event = dict(event)
        industry_id = event["industry_id"]

        # 获取该产业的所有链条地图
        chains = conn.execute(
            "SELECT * FROM industry_chains WHERE industry_id=?", (industry_id,)).fetchall()

        chain_contexts = []
        for chain in chains:
            nodes = conn.execute(
                "SELECT * FROM chain_nodes WHERE chain_id=? ORDER BY node_order",
                (chain["id"],)).fetchall()
            edges = conn.execute("""
                SELECT e.*, fn.node_name as from_name, tn.node_name as to_name
                FROM chain_edges e
                JOIN chain_nodes fn ON e.from_node_id = fn.id
                JOIN chain_nodes tn ON e.to_node_id = tn.id
                WHERE e.chain_id=?""", (chain["id"],)).fetchall()
            players = conn.execute("""
                SELECT p.*, n.node_name FROM node_players p
                JOIN chain_nodes n ON p.node_id = n.id
                WHERE p.node_id IN (SELECT id FROM chain_nodes WHERE chain_id=?)""",
                (chain["id"],)).fetchall()

            chain_contexts.append({
                "chain_id": chain["id"],
                "chain_name": chain["chain_name"],
                "nodes": [{"id": n["id"], "name": n["node_name"], "layer": n["layer"]} for n in nodes],
                "edges": [{"from": e["from_name"], "to": e["to_name"],
                           "mechanism": e["mechanism"], "lag": e["normal_lag"],
                           "strength": e["strength"]} for e in edges],
                "players": [{"node": p["node_name"], "name": p["company_name"],
                             "ticker": p["ticker"], "company_id": p["company_id"]} for p in players]
            })
    finally:
        conn.close()

    # 构造 LLM prompt
    chains_json = json.dumps(chain_contexts, ensure_ascii=False, indent=1)
    prompt = f"""你是产业研究分析师。一个扰动事件发生了，请沿产业链推理其传导影响。

【事件】
标题：{event['title']}
日期：{event['event_date']}
描述：{event.get('description', '')}
发生节点ID：{event.get('node_id', '未指定')}

【产业链条地图】
{chains_json}

【推理要求】
对这个事件，沿链条推理：
1. 事件直接影响哪个节点？
2. 沿链条传导到哪些下游/上游节点？
3. 每个受影响节点上的关键公司受到什么影响？
4. 传导方向（正面/负面/中性）、强度（强/中/弱）、时滞
5. 有没有对冲/替代因素？
6. 对CEO的行动建议

【输出格式】JSON 数组，每条传导记录：
[{{
  "chain_id": 链条ID,
  "target_node": "受影响节点名",
  "target_ticker": "受影响公司股票代码（如有）",
  "path_nodes": [经过的节点ID序列],
  "direction": "正面/负面/中性",
  "strength": "强/中/弱",
  "lag": "预计时滞",
  "mechanism": "传导机制",
  "hedge": "对冲/替代因素（无则留空）",
  "action_hint": "给CEO的一句话行动提示"
}}]

只输出 JSON 数组，不要额外文字。"""

    results = llm_client.chat_json(prompt, tier="strong", temperature=0.3, max_tokens=4000, timeout=180)

    # 入库
    saved = []
    # 构建 ticker → company_id 和 node_name → node_id 的映射
    conn = get_conn()
    try:
        for r in results if isinstance(results, list) else [results]:
            chain_id = r.get("chain_id")
            if not chain_id:
                continue
            # 找 target_node_id
            target_node_id = None
            target_node = r.get("target_node", "")
            if target_node:
                nr = conn.execute(
                    "SELECT id FROM chain_nodes WHERE chain_id=? AND node_name=?",
                    (chain_id, target_node)).fetchone()
                if nr:
                    target_node_id = nr["id"]
            # 找 target_company_id
            target_company_id = None
            ticker = r.get("target_ticker", "")
            if ticker:
                cr = conn.execute("SELECT id FROM companies WHERE ticker=?", (ticker,)).fetchone()
                if cr:
                    target_company_id = cr["id"]

            rec = add_transmission(
                event_id=event_id, chain_id=chain_id,
                target_company_id=target_company_id,
                target_node_id=target_node_id,
                path_nodes=r.get("path_nodes", []),
                direction=r.get("direction", ""),
                strength=r.get("strength", ""),
                lag=r.get("lag", ""),
                mechanism=r.get("mechanism", ""),
                hedge=r.get("hedge", ""),
                action_hint=r.get("action_hint", ""))
            saved.append(rec)
    finally:
        conn.close()

    return saved
